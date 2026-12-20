"""generate_post_image: one on-brand image for a saved post, for the post copy goal (paid).

The model never writes the request the image provider receives, and never
writes the record's image fields. It writes a scene description (the post's
`image_prompt`, saved with `save_post`) and then calls this tool with the plan
item's key. Code does the rest:

- the request is `style_prefix(profile)` + " Scene: " + the scene cut to
  MAX_SCENE characters. The prefix is built from the Business Profile's
  colours and style words and always ends with the instruction that the
  image contains no text, letters, logos or watermarks (image models draw
  Arabic and most other text as broken letters, and a post's text belongs
  in its caption). The scene comes after the prefix, so it cannot replace
  it; a scene that asks for text, quotes, or is not written in Latin letters
  is refused before anything is sent (`scene_problem`);
- the image is checked (PNG, JPEG or WebP by its header bytes; width and
  height read from the header, at least MIN_SHORT_SIDE px on the short
  side), written by code into the run's folder under an ASCII name made
  from the plan item key, with a JSON sidecar holding the request, model
  and cost, and its path, request, model and cost are written into the
  post record by code (`image_status` "generated").

Money and the record being processed:

- one record, one paid image. An image already on disk for this plan item
  is attached again at no cost (a continuation, or a post whose copy was
  saved again, which clears its image fields); at most MAX_ATTEMPTS paid
  requests are made per record in a run, so a provider that keeps
  returning unusable images cannot be paid for again and again;
- the image cap is held here, not in the prompt: the first `image_cap`
  plan items of the run's frozen selection (its order) get images, a later
  one gets `image_status` "over_cap" and no request. The order is the
  selection's, not the order calls arrive in, so which posts have images
  does not depend on retries or continuations;
- the tool reports what it cost with `report_cost`: the provider's reported
  cost (else the configured estimate, `GeneratedImage.cost_usd`), and 0.0
  on every path that sends nothing, so the goal guard charges exactly that.
  A provider error is raised as PostImageError with the provider's
  `request_sent` / `cost_usd` (goals/guard.py `_settle` charges by them). An
  unusable image was paid for: its cost is reported once and the error
  says it is not kept; nothing is retried by the tool.

The tool cannot see which record the runner is processing (the save tool's
SaveContext is not a Toolbox service), so it takes the plan item key as an
argument and checks it against the run's selection; the cap and the
one-image rule hold whatever key the model sends.

The provider is `Toolbox.services["image_provider"]` (the goal runner's
`image_provider=`), else `providers.image.image_provider()`, which reads
IMAGE_PROVIDER; it is resolved at the first request, so a run with images
off never needs one.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from langchain_core.tools import BaseTool, StructuredTool

from marketing.core import settings  # noqa: F401  (loads .env before the os.getenv below)
from marketing.core.profile import load_profile
from marketing.core.store import Item, Store
from marketing.core.text import slug
from marketing.goals.criteria import image_format, image_size
from marketing.providers import image
from marketing.tools.metering import ToolCost, report_cost

if TYPE_CHECKING:
    from marketing.tools import Toolbox

TOOL_NAME = "generate_post_image"
POST_KIND = "post"            # the post copy goal's item kind
PLAN_KIND = "plan_item"       # the content plan goal's item kind (the posts' parents)
IMAGES_INPUT = "images"       # the goal's input that switches images on
CAP_INPUT = "image_cap"       # the goal's input that caps the number of images
IMAGES_FOLDER = "images"      # inside the run's folder
MIN_SHORT_SIDE = 512          # px; plan, M13 "Done"
MAX_SCENE = 600               # characters of the scene description sent
MAX_ATTEMPTS = 2              # paid requests per record in one run
MAX_STYLE_ITEMS = 8           # colours, and style words, taken from the profile
MAX_STYLE_CHARS = 60          # characters kept of one colour or style word
GENERATED = "generated"
OVER_CAP = "over_cap"
NO_TEXT = "The image contains no text, letters, numbers, logos or watermarks of any kind."
# Story and short-video posts are vertical; everything else square, which
# every channel shows uncropped in the feed. A house rule.
VERTICAL_FORMATS = frozenset({"story", "short_video"})

# Words that ask an image model to draw text. A scene with one of them is
# refused (the caption carries the text); so is a double-quoted string, the
# usual way to say "write this".
_TEXT_REQUEST = re.compile(
    r"\b(text|texts|caption|captions|word|words|letter|letters|lettering|typography|typeface|font|fonts|"
    r"logo|logos|watermark|watermarks|headline|headlines|slogan|slogans|tagline|written|writing|"
    r"signage|label|labels|labelled|labeled|quote|quotes|says|saying|reads|inscription|title|titles)\b",
    re.IGNORECASE)
_QUOTES = re.compile(r"[\"“”«»„]")


class PostImageError(RuntimeError):
    """An image request that failed. request_sent / cost_usd as on providers.image.MediaProviderError."""

    def __init__(self, message: str, *, request_sent: bool, cost_usd: float | None = None) -> None:
        super().__init__(message)
        self.request_sent = request_sent
        self.cost_usd = cost_usd


# ---- the style prefix ----------------------------------------------------------------


def _style_items(values: Any) -> list[str]:
    items: list[str] = []
    for value in values if isinstance(values, (list, tuple)) else []:
        text = " ".join(str(value).split())[:MAX_STYLE_CHARS].strip()
        if text and text not in items:
            items.append(text)
    return items[:MAX_STYLE_ITEMS]


def style_prefix(profile: Any) -> str:
    """The start of every image request, built from the profile's visual style; ends with NO_TEXT.

    Colours and style words are used as the owner typed them (hex codes,
    colour names, Arabic words alike), each on one line and cut to length,
    so a profile field cannot add instructions of its own. A profile
    without them still gets the no-text instruction.
    """
    style = getattr(profile, "visual_style", None)
    if style is None and isinstance(profile, Mapping):
        style = profile.get("visual_style")
    if isinstance(style, Mapping):
        colours, words = style.get("colours"), style.get("style_words")
    else:
        colours, words = getattr(style, "colours", None), getattr(style, "style_words", None)
    colour_text = ", ".join(_style_items(colours)) or "not specified"
    style_text = ", ".join(_style_items(words)) or "not specified"
    return (f"An on-brand image for a social media post. Brand colours: {colour_text}. "
            f"Visual style: {style_text}. {NO_TEXT}")


def image_request(profile: Any, scene: str) -> str:
    """What the provider receives: the code-built prefix, then the scene cut to MAX_SCENE characters."""
    return f"{style_prefix(profile)} Scene: {' '.join(scene.split())[:MAX_SCENE]}"


def scene_problem(scene: str) -> str:
    """Why a scene description cannot be sent, as an instruction for the agent; "" when it can."""
    text = " ".join(str(scene or "").split())
    if not text:
        return "image_prompt is empty: describe the scene the image shows, in English."
    foreign = [c for c in text if c.isalpha() and not unicodedata.name(c, "").startswith("LATIN")]
    if foreign:
        return ("image_prompt must be written in English (Latin letters only): image models draw other "
                "scripts as broken letters.")
    hits = sorted({match.group(0).lower() for match in _TEXT_REQUEST.finditer(text)})
    if hits or _QUOTES.search(text):
        named = ", ".join(hits) if hits else "a quoted phrase"
        return (f"image_prompt asks for text in the image ({named}). Describe only what is seen: people, "
                "objects, place, light. The post's words go in copy_text, never in the image.")
    return ""


# ---- configuration ---------------------------------------------------------------------


def configured_image_model() -> dict[str, Any]:
    """The image provider IMAGE_PROVIDER names, read now, for the owner's approval question.

    {"provider", "model", "estimated_usd_per_image", "problem"}; problem is
    "" when images can be made. The fake provider is free; OpenRouter is
    reserved and, when it reports no cost, charged at IMAGE_ESTIMATED_USD.
    """
    choice = (os.getenv("IMAGE_PROVIDER") or "").strip().lower()
    problem = ""
    try:
        per_image = image.image_estimated_usd()
    except image.MediaConfigError as exc:
        per_image, problem = image.DEFAULT_IMAGE_ESTIMATED_USD, str(exc)
    if choice == "fake":
        return {"provider": "fake", "model": image.FakeImages.model, "estimated_usd_per_image": 0.0,
                "problem": problem}
    if choice == "openrouter":
        model = (os.getenv("IMAGE_MODEL") or "").strip()
        if not model:
            problem = problem or ("IMAGE_PROVIDER is openrouter but IMAGE_MODEL is not set; name an "
                                  "OpenRouter image model in .env.")
        elif not (os.getenv("OPENROUTER_API_KEY") or "").strip():
            problem = problem or "IMAGE_PROVIDER is openrouter but OPENROUTER_API_KEY is not set in .env."
        return {"provider": "openrouter", "model": model, "estimated_usd_per_image": per_image,
                "problem": problem}
    if not choice:
        return {"provider": "", "model": "", "estimated_usd_per_image": per_image, "problem": problem or (
            "IMAGE_PROVIDER is not set, so no image can be made. Set IMAGE_PROVIDER=openrouter (with "
            "IMAGE_MODEL and OPENROUTER_API_KEY) or IMAGE_PROVIDER=fake in .env, or run without images.")}
    return {"provider": choice, "model": "", "estimated_usd_per_image": per_image,
            "problem": problem or f"IMAGE_PROVIDER={choice!r} is not known; use 'openrouter' or 'fake'."}


def image_setup_problem() -> str:
    """A problem with the image settings that holds whether or not a run makes images; "" when none.

    An unset IMAGE_PROVIDER is not one of them: a run without images needs
    none (see the post copy goal's preflight).
    """
    if not (os.getenv("IMAGE_PROVIDER") or "").strip():
        try:
            image.image_estimated_usd()
        except image.MediaConfigError as exc:
            return str(exc)
        return ""
    return str(configured_image_model()["problem"])


# ---- cost ------------------------------------------------------------------------------


def _estimate(args: Mapping[str, Any]) -> float:
    """IMAGE_ESTIMATED_USD: one image at the configured estimate (the guard reserves it before the call)."""
    return image.image_estimated_usd()


# The tool reports its real cost itself (0.0 when it sends nothing), so there
# is no `actual` rule: a call that says nothing is charged the estimate.
POST_IMAGE_COST = ToolCost(estimate=_estimate)


# ---- files -----------------------------------------------------------------------------


def file_stem(plan_item: str) -> str:
    """The ASCII file name (without extension) of a plan item's image: a slug and 8 hex of its sha1."""
    digest = hashlib.sha1(plan_item.encode("utf-8")).hexdigest()[:8]
    return f"{slug(plan_item, 'post', max_length=60)}-{digest}"


_EXTENSIONS = {"png": ".png", "jpeg": ".jpg", "webp": ".webp"}


def _write(path: Path, data: bytes) -> None:
    """Write beside the final name, then move over it, so no reader sees half a file."""
    partial = path.with_name(path.name + ".part")
    partial.write_bytes(data)
    partial.replace(path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _existing_image(folder: Path, stem: str) -> Path | None:
    for extension in _EXTENSIONS.values():
        path = folder / f"{stem}{extension}"
        if path.is_file():
            return path
    return None


# ---- the tool --------------------------------------------------------------------------


def _selection(store: Store, run_id: int) -> list[str]:
    """The run's frozen selection (the runner's `selection` step row), in its order."""
    for step in store.list_steps(run_id):
        if step.kind == "selection" and isinstance(step.args, dict):
            return [str(key) for key in step.args.get("keys") or ()]
    return []


def _aspect_ratio(store: Store, upstream_run_id: int | None, plan_item: str) -> str:
    parent = (store.get_item_by_key(kind=PLAN_KIND, item_key=plan_item, run_id=upstream_run_id)
              if upstream_run_id is not None else None)
    post_format = str(parent.data.get("format") or "") if parent is not None else ""
    return "9:16" if post_format in VERTICAL_FORMATS else "1:1"


def make_post_image(toolbox: Toolbox) -> BaseTool:
    """Build the tool for one run's Toolbox.

    services: store, client, goal, run_id, run_dir and image_provider (goal runner).
    """
    services = toolbox.services
    root = Path(toolbox.root)
    lock = threading.Lock()  # saves in one model reply run in parallel; the cap must hold across them

    def attach(store: Store, post: Item, fields: Mapping[str, Any]) -> None:
        data = {**post.data, **fields}
        if data != post.data:
            store.save_item(post.client, post.run_id, post.goal, post.kind, post.scope, post.item_key, data,
                            source_url=post.source_url, parent_key=post.parent_key)

    def generate(plan_item: str) -> str:
        store: Store = services["store"]
        run_id = int(services["run_id"])
        run = store.get_run(run_id)
        if run is None:
            raise PostImageError("The run is gone; nothing was sent.", request_sent=False)
        if not run.inputs.get(IMAGES_INPUT):
            report_cost(0.0)
            return "Images are off for this run: this post needs no image. The post is done; stop."
        keys = _selection(store, run_id)
        if plan_item not in keys:
            report_cost(0.0)
            return (f"Not generated: {plan_item!r} is not one of this run's plan items. Use the key of the "
                    "record you were given.")
        posts = [item for item in store.list_items(run_id=run_id, kind=POST_KIND, parent_key=plan_item)
                 if not item.deleted]
        if not posts:
            report_cost(0.0)
            return "Not generated: save the post with save_post first, then call generate_post_image again."
        post = posts[0]
        cap = int(run.inputs.get(CAP_INPUT) or 0)
        if keys.index(plan_item) >= cap:
            report_cost(0.0)
            attach(store, post, {"image_status": OVER_CAP, "image_path": "", "image_request": "",
                                 "image_model": "", "image_cost_usd": None})
            return (f"No image for this post: the run makes images for its first {cap} posts only (the image "
                    "cap). The post is complete without one; stop.")

        folder = Path(services["run_dir"]) / IMAGES_FOLDER
        stem = file_stem(plan_item)
        sidecar = folder / f"{stem}.json"
        found = _existing_image(folder, stem)
        if found is not None:
            # Paid for earlier in this run: attached again, never bought again.
            report_cost(0.0)
            meta = _read_json(sidecar)
            relative = found.relative_to(root).as_posix()
            attach(store, post, {"image_status": GENERATED, "image_path": relative,
                                 "image_request": str(meta.get("request") or ""),
                                 "image_model": str(meta.get("model") or ""),
                                 "image_cost_usd": meta.get("cost_usd")})
            return f"The image for this post already exists ({relative}); no new image was bought. Stop."

        attempts = int(_read_json(sidecar).get("attempts") or 0)
        if attempts >= MAX_ATTEMPTS:
            report_cost(0.0)
            return (f"Not generated: this post already had {attempts} paid image requests in this run, the "
                    "most allowed. Stop; the owner will see that it has no image.")
        scene = str(post.data.get("image_prompt") or "")
        problem = scene_problem(scene)
        if problem:
            report_cost(0.0)
            return f"Not generated: {problem} Save the post again with save_post, then call this tool again."

        profile = load_profile(store, run.client)
        request = image_request(profile, scene)
        try:
            provider = services.get("image_provider") or image.image_provider()
        except image.MediaConfigError as exc:
            raise PostImageError(f"No image provider is configured ({exc}). Nothing was sent; stop.",
                                 request_sent=False) from None
        folder.mkdir(parents=True, exist_ok=True)
        # Counted before the request leaves: a request whose answer is lost
        # (a timeout, a crash) may still have been paid for.
        _write(sidecar, json.dumps({"plan_item": plan_item, "attempts": attempts + 1}).encode("utf-8"))
        try:
            aspect = _aspect_ratio(store, run.upstream_run_id, plan_item)
            made = provider.generate(request, aspect_ratio=aspect, output_format="png")
        except image.MediaProviderError as exc:
            if not exc.request_sent:
                _write(sidecar, json.dumps({"plan_item": plan_item, "attempts": attempts}).encode("utf-8"))
            raise PostImageError(f"The image provider failed: {exc}. Do not call again for this post unless "
                                 "the error says nothing was sent.", request_sent=exc.request_sent,
                                 cost_usd=exc.cost_usd) from None
        report_cost(made.cost_usd)  # paid: the provider's figure, else the configured estimate
        kind = image_format(made.data[:16])
        size = image_size(made.data)
        if kind is None or size is None or min(size) < MIN_SHORT_SIDE:
            what = "not a PNG, JPEG or WebP image" if kind is None or size is None else \
                f"{size[0]}x{size[1]} px, under {MIN_SHORT_SIDE} px on its short side"
            raise PostImageError(f"The provider returned an image that cannot be used ({what}). It was paid "
                                 "for once and is not kept.", request_sent=True, cost_usd=made.cost_usd)
        path = folder / f"{stem}{_EXTENSIONS[kind]}"
        _write(path, made.data)
        meta = {"plan_item": plan_item, "attempts": attempts + 1, "request": request, "model": made.model,
                "cost_usd": made.cost_usd, "cost_reported": made.cost_reported, "width": size[0],
                "height": size[1]}
        _write(sidecar, json.dumps(meta, ensure_ascii=False).encode("utf-8"))
        relative = path.relative_to(root).as_posix()
        attach(store, post, {"image_status": GENERATED, "image_path": relative, "image_request": request,
                             "image_model": made.model, "image_cost_usd": made.cost_usd})
        return f"Image saved for this post: {relative} ({size[0]}x{size[1]} px). The post is complete; stop."

    def generate_post_image(plan_item: str) -> str:
        """Make the image of a saved post from its image_prompt, and attach it to the post.

        plan_item: the key of the plan item you are writing the post for (the record's "key").
        """
        with lock:
            return generate(plan_item.strip())

    return StructuredTool.from_function(
        func=generate_post_image, name=TOOL_NAME,
        description=("Make the image of a post you saved with save_post, from its image_prompt (paid, at "
                     "most one image per post), and attach it to the post. Call it once, in a reply after "
                     "save_post answered 'Saved'. It also says when the run makes no image for this post."))
