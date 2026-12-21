"""generate_post_image: one on-brand image for a saved post, for the post copy goal (paid).

The model never writes the request the image provider receives, and never
writes the record's image fields. It writes a scene description (the post's
`image_prompt`, saved with `save_post`) and then calls this tool with the plan
item's key. Code does the rest:

- the request is `style_prefix(profile)` + " Scene: " + the scene cut to
  MAX_SCENE characters + NO_TEXT again. The prefix is built from the Business
  Profile's colours and style words and ends with the instruction that the
  image contains no text, letters, logos or watermarks (image models draw
  Arabic and most other text as broken letters, and a post's text belongs in
  its caption); the same instruction closes the request, so it is the last
  thing the image model reads whatever the scene says;
- `text_problems` refuses a scene (and drops a profile colour or style word,
  listed in the owner's approval) that names a carrier of writing (sign,
  banner, menu, label, logo, caption, ...) or a verb of writing (spelling,
  saying, reading, listing, written), has an all-capitals word, a digit with
  % or a currency, quotation marks, letters outside the Latin script, or
  words aimed at the image model (ignore, instead, rules, a second "Scene:").
  This LOWERS the risk of text or of instructions in the picture; it does
  not remove it: a blocklist cannot recognise every way of asking, and an
  image model can draw text nobody asked for;
- the image is checked by its structure (`criteria.image_check`: PNG chunks
  and CRCs, JPEG segments, WebP RIFF size; at least MIN_SHORT_SIDE px on the
  short side), written by code into the run's folder under an ASCII name made
  from the plan item key and a hash of the exact request, with a JSON
  sidecar holding the request, model and cost, and its path, request, model
  and cost are written into the post record by code (`image_status`
  "generated").

Money:

- the owner approved the images for one provider, model and per-image
  estimate (the run's `images` approval). Before any request the tool reads
  that approval from the store and compares it with the provider it is about
  to call (its name, `model` and `estimated_usd`, not the environment): a
  different provider or model, or a higher estimate, is refused with nothing
  sent and nothing charged, and so is a run with no approved `images`
  question. A lower estimate passes: it cannot make the run spend more than
  the owner agreed to. A new run asks again;
- one request, one image: an image already on disk for the same request
  (the same profile style and the same scene) is attached again at no cost
  (a continuation, or a post whose copy was saved again); a changed scene is
  a new request and a new paid image. At most MAX_ATTEMPTS paid requests are
  made per post in a run, whatever the scenes, so a provider that keeps
  returning unusable images cannot be paid for again and again; the owner is
  shown that upper bound (count x MAX_ATTEMPTS x estimate), which holds at
  the approved price only. A provider may report more for an image: after
  the first image charged above the approved price, the run makes no more
  paid requests (`overcharge`: a marker file written the moment the answer
  arrives, and the run's step rows), so at most one image goes over, by an
  amount nobody knows in advance; the posts left without an image fail
  their image criteria like a post whose image failed;
- the image cap is held here, not in the prompt: the first `image_cap` plan
  items of the run's frozen selection (its order) get images, a later one
  gets `image_status` "over_cap", an `image_note` saying so, and no request;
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
IMAGE_PROVIDER; it is resolved at the first paid request, so a run with
images off never needs one.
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
from marketing.goals.criteria import image_check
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

# Things that carry writing, and verbs of writing: a scene that names one asks
# the image model, plainly or not, to draw text (the caption carries the text).
_WRITING = re.compile(
    r"\b(text|texts|textual|caption|captions|subtitle|subtitles|word|words|wording|letter|letters|"
    r"lettering|lettered|typography|typeface|font|fonts|logo|logos|watermark|watermarks|headline|"
    r"headlines|slogan|slogans|tagline|taglines|sign|signs|signage|signboard|signboards|banner|banners|"
    r"poster|posters|placard|placards|billboard|billboards|menu|menus|chalkboard|chalkboards|blackboard|"
    r"blackboards|whiteboard|whiteboards|label|labels|labelled|labeled|labelling|labeling|inscription|"
    r"inscribed|title|titles|quote|quotes|quoted|quoting|write|writes|wrote|writing|written|spell|spells|"
    r"spelled|spelt|spelling|say|says|said|saying|read|reads|reading|list|lists|listed|listing)\b",
    re.IGNORECASE)
# Words aimed at the model that reads the request, not at the picture.
_INSTRUCTION = re.compile(r"\b(ignore|ignores|ignoring|instead|rule|rules|disregard|override|overrides)\b",
                          re.IGNORECASE)
_SCENE_LABEL = re.compile(r"\bscene\s*:", re.IGNORECASE)  # the code writes the only "Scene:"
_HEX_COLOUR = re.compile(r"#[0-9A-Fa-f]{3,8}\b")             # #F5F0E6 is a colour, not a word in capitals
_ALL_CAPS = re.compile(r"\b[A-Z]{2,}\b")
_MONEY = re.compile(r"[%$€£¥₹]|\d\s*(?:usd|eur|gbp|egp|sar|aed)\b", re.IGNORECASE)
_QUOTES = re.compile(r"[\"“”«»„`]")


class PostImageError(RuntimeError):
    """An image request that failed. request_sent / cost_usd as on providers.image.MediaProviderError."""

    def __init__(self, message: str, *, request_sent: bool, cost_usd: float | None = None) -> None:
        super().__init__(message)
        self.request_sent = request_sent
        self.cost_usd = cost_usd


# ---- the style prefix ----------------------------------------------------------------


def text_problems(text: str) -> list[str]:
    """What in a text sent to the image model could ask it for text or give it instructions; [] when nothing.

    Used for the agent's scene and for each profile colour and style word.
    A blocklist: it lowers the risk, it cannot remove it.
    """
    text = " ".join(str(text or "").split())
    problems = []
    if any(c.isalpha() and not unicodedata.name(c, "").startswith("LATIN") for c in text):
        problems.append("letters outside the Latin script (image models draw them as broken letters)")
    writing = sorted({m.group(0).lower() for m in _WRITING.finditer(text)})
    if writing:
        problems.append(f"words about writing or things that carry it ({', '.join(writing)})")
    caps = sorted(set(_ALL_CAPS.findall(_HEX_COLOUR.sub(" ", text))))
    if caps:
        problems.append(f"words in capitals ({', '.join(caps)})")
    if _MONEY.search(text):
        problems.append("a percentage, a currency sign or a price")
    if _QUOTES.search(text):
        problems.append("quotation marks")
    orders = sorted({m.group(0).lower() for m in _INSTRUCTION.finditer(text)})
    if _SCENE_LABEL.search(text):
        orders.append("scene:")
    if orders:
        problems.append(f"instructions to the image model ({', '.join(orders)})")
    return problems


def _style_values(profile: Any) -> tuple[Any, Any]:
    style = getattr(profile, "visual_style", None)
    if style is None and isinstance(profile, Mapping):
        style = profile.get("visual_style")
    if isinstance(style, Mapping):
        return style.get("colours"), style.get("style_words")
    return getattr(style, "colours", None), getattr(style, "style_words", None)


def _style_items(values: Any) -> tuple[list[str], list[str]]:
    """(kept, left out): each value on one line, cut to length; one that fails text_problems is left out."""
    kept: list[str] = []
    left_out: list[str] = []
    for value in values if isinstance(values, (list, tuple)) else []:
        text = " ".join(str(value).split())[:MAX_STYLE_CHARS].strip()
        if not text or text in kept or text in left_out:
            continue
        (left_out if text_problems(text) else kept).append(text)
    return kept[:MAX_STYLE_ITEMS], left_out


def left_out_of_style(profile: Any) -> list[str]:
    """The profile's colours and style words that are NOT put into image requests (text_problems)."""
    colours, words = _style_values(profile)
    return _style_items(colours)[1] + _style_items(words)[1]


def style_prefix(profile: Any) -> str:
    """The start of every image request, built from the profile's visual style; ends with NO_TEXT.

    Each colour and style word is put on one line and cut to length; one
    that could ask for text or carry an instruction (`text_problems`) is
    left out and named in the owner's approval (`left_out_of_style`). A
    profile without usable ones still gets the no-text instruction.
    """
    colours, words = _style_values(profile)
    colour_text = ", ".join(_style_items(colours)[0]) or "not specified"
    style_text = ", ".join(_style_items(words)[0]) or "not specified"
    return (f"An on-brand image for a social media post. Brand colours: {colour_text}. "
            f"Visual style: {style_text}. {NO_TEXT}")


def image_request(profile: Any, scene: str) -> str:
    """What the provider receives: the prefix, the scene cut to MAX_SCENE characters, then NO_TEXT again.

    The no-text instruction comes last so the image model's final
    instruction is always that one, whatever the scene says.
    """
    return f"{style_prefix(profile)} Scene: {' '.join(scene.split())[:MAX_SCENE]} {NO_TEXT}"


def scene_problem(scene: str) -> str:
    """Why a scene description cannot be sent, as an instruction for the agent; "" when it can."""
    text = " ".join(str(scene or "").split())
    if not text:
        return "image_prompt is empty: describe the scene the image shows, in English."
    problems = text_problems(text)
    if not problems:
        return ""
    return (f"image_prompt cannot be sent to the image model: it has {'; '.join(problems)}. Describe only "
            "what is seen, in plain English: people, objects, place, light, mood. Name no sign, menu, "
            "label or other thing that carries writing; the post's words go in copy_text.")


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


# ---- cost ------------------------------------------------------------------------------


def _estimate(args: Mapping[str, Any]) -> float:
    """One image at the per-image estimate the owner is shown (configured_image_model), reserved first.

    One call sends at most one request, and a post gets at most MAX_ATTEMPTS
    paid requests, so what the guard reserves for images in a run is at most
    count x MAX_ATTEMPTS x this estimate: the upper bound in the approval.
    The fake provider is free (0.0). A call to a provider other than the
    approved one is refused by the tool before anything is sent.
    """
    return float(configured_image_model()["estimated_usd_per_image"])


# The tool reports its real cost itself (0.0 when it sends nothing), so there
# is no `actual` rule: a call that says nothing is charged the estimate.
POST_IMAGE_COST = ToolCost(estimate=_estimate)


# ---- files -----------------------------------------------------------------------------


def file_stem(plan_item: str) -> str:
    """The ASCII name of a plan item's files: a slug and 8 hex of its sha1 (the attempts sidecar)."""
    digest = hashlib.sha1(plan_item.encode("utf-8")).hexdigest()[:8]
    return f"{slug(plan_item, 'post', max_length=60)}-{digest}"


def image_stem(plan_item: str, request: str) -> str:
    """The ASCII name of the image made from one exact request: re-attached only for the same request."""
    return f"{file_stem(plan_item)}-{hashlib.sha256(request.encode('utf-8')).hexdigest()[:12]}"


def provider_identity(provider: Any) -> tuple[str, str, float | None]:
    """(provider name, model, per-image estimate) of the provider object a request would really use."""
    if isinstance(provider, image.FakeImages):
        name = "fake"
    elif isinstance(provider, image.OpenRouterImages):
        name = "openrouter"
    else:
        name = str(getattr(provider, "provider_name", "") or type(provider).__name__)
    price = getattr(provider, "estimated_usd", None)
    known = float(price) if isinstance(price, (int, float)) and not isinstance(price, bool) else None
    return name, str(getattr(provider, "model", "") or ""), known


def approved_images(store: Store, run_id: int) -> dict[str, Any] | None:
    """The payload of this run's approved `images` question, or None when there is none."""
    for approval in store.list_approvals(run_id):
        if approval.kind == "point" and approval.point == IMAGES_INPUT and approval.status == "approved":
            return dict(approval.payload)
    return None


def approval_mismatch(approved: Mapping[str, Any], provider: Any) -> list[str]:
    """What differs between the approved images and the provider about to be called; [] when nothing.

    A lower per-image estimate is not a difference: it cannot spend more
    than the owner agreed to.
    """
    name, model, price = provider_identity(provider)
    changes = []
    if name != approved.get("image_provider"):
        changes.append(f"the provider is {name!r}, the owner approved {approved.get('image_provider')!r}")
    if model != approved.get("image_model"):
        changes.append(f"the model is {model!r}, the owner approved {approved.get('image_model')!r}")
    agreed = approved.get("estimated_usd_per_image")
    if price is None or not isinstance(agreed, (int, float)) or price > float(agreed) + 1e-9:
        shown = "unknown" if price is None else f"${price:.4f}"
        changes.append(f"the estimate per image is {shown}, the owner approved "
                       f"${float(agreed or 0):.4f}")
    return changes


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


PRICE_TOLERANCE = 1e-9
OVERCHARGE_FILE = "overcharged.json"  # in the run's images folder


def _mark_overcharge(folder: Path, plan_item: str, charged: float, agreed: float) -> None:
    """Record that the provider charged more for one image than the owner approved (first one kept)."""
    marker = folder / OVERCHARGE_FILE
    if not marker.is_file():
        _write(marker, json.dumps({"plan_item": plan_item, "charged_usd": charged,
                                   "approved_usd": agreed}).encode("utf-8"))


def overcharge(store: Store, run_id: int, folder: Path, agreed: float) -> float | None:
    """What one image of this run cost above the approved per-image price, or None when none did.

    The owner approved "at most count x attempts x price". A provider can
    report more than the price for an image; after the first such image the
    run buys no more. Two sources, either one is enough:

    - a marker file in the run's images folder, written by the tool in the
      same call, right after the provider's answer and before the cost is
      reported or the image checked, so a crash after that point cannot lose
      it (a crash in the instant between the answer and the write loses the
      step row as well: the cost of a call in flight when the process dies
      is not recorded, as for model calls);
    - the run's `generate_post_image` step rows, which hold the reported cost
      the guard charged (written later, by the step writer thread).

    Calls are serialised by the tool's lock, so of several calls in one model
    reply only the first can be charged above the price: the overrun is one
    image, of an amount nobody knows in advance.
    """
    marker = _read_json(folder / OVERCHARGE_FILE)
    charged = marker.get("charged_usd")
    price = float(charged) if isinstance(charged, (int, float)) and not isinstance(charged, bool) else None
    if price is not None and price > agreed + PRICE_TOLERANCE:
        return price
    for step in store.list_steps(run_id):
        if step.kind == "tool" and step.name == TOOL_NAME and step.cost_usd > agreed + PRICE_TOLERANCE:
            return float(step.cost_usd)
    return None


def over_cap_note(cap: int) -> str:
    """What a post over the image cap shows instead of an image (record, publish payload)."""
    return f"no image (over the image limit of {cap})"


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
                                 "image_model": "", "image_cost_usd": None,
                                 "image_note": over_cap_note(cap)})
            return (f"No image for this post: the run makes images for its first {cap} posts only (the image "
                    "cap). The post is complete without one; stop.")

        scene = str(post.data.get("image_prompt") or "")
        problem = scene_problem(scene)
        if problem:
            report_cost(0.0)
            return f"Not generated: {problem} Save the post again with save_post, then call this tool again."
        request = image_request(load_profile(store, run.client), scene)

        folder = Path(services["run_dir"]) / IMAGES_FOLDER
        stem = image_stem(plan_item, request)
        found = _existing_image(folder, stem)
        if found is not None:
            # The same request was paid for earlier in this run: attached again, never bought again.
            report_cost(0.0)
            meta = _read_json(folder / f"{stem}.json")
            relative = found.relative_to(root).as_posix()
            attach(store, post, {"image_status": GENERATED, "image_path": relative, "image_request": request,
                                 "image_model": str(meta.get("model") or ""),
                                 "image_cost_usd": meta.get("cost_usd"), "image_note": ""})
            return f"The image for this post already exists ({relative}); no new image was bought. Stop."

        counter = folder / f"{file_stem(plan_item)}.json"  # paid requests for this post, whatever the scene
        attempts = int(_read_json(counter).get("attempts") or 0)
        if attempts >= MAX_ATTEMPTS:
            report_cost(0.0)
            return (f"Not generated: this post already had {attempts} paid image requests in this run, the "
                    "most allowed. Stop; the owner will see that it has no image.")
        try:
            provider = services.get("image_provider") or image.image_provider()
        except image.MediaConfigError as exc:
            raise PostImageError(f"No image provider is configured ({exc}). Nothing was sent; stop.",
                                 request_sent=False) from None
        approved = approved_images(store, run_id)
        changes = (["this run has no approved question about its images"] if approved is None
                   else approval_mismatch(approved, provider))
        if changes:
            report_cost(0.0)
            return ("Not generated: the images are not the ones the owner approved: " + "; ".join(changes)
                    + ". Nothing was sent and nothing was charged. Stop. The owner can start a new run, "
                    "which asks about the images again.")
        agreed = float((approved or {}).get("estimated_usd_per_image") or 0.0)  # approved is set here
        over = overcharge(store, run_id, folder, agreed)
        if over is not None:
            report_cost(0.0)
            return (f"Not generated: the image provider charged ${over:.4f} for an image the owner approved "
                    f"at ${agreed:.4f}, so no more images are made in this run. Nothing was sent and nothing "
                    "was charged. Stop; the owner will see that this post has no image. A new run asks the "
                    "owner again, with the real price.")
        folder.mkdir(parents=True, exist_ok=True)
        # Counted before the request leaves: a request whose answer is lost
        # (a timeout, a crash) may still have been paid for.
        _write(counter, json.dumps({"plan_item": plan_item, "attempts": attempts + 1}).encode("utf-8"))
        try:
            aspect = _aspect_ratio(store, run.upstream_run_id, plan_item)
            made = provider.generate(request, aspect_ratio=aspect, output_format="png")
        except image.MediaProviderError as exc:
            if not exc.request_sent:
                _write(counter, json.dumps({"plan_item": plan_item, "attempts": attempts}).encode("utf-8"))
            if exc.cost_usd is not None and exc.cost_usd > agreed + PRICE_TOLERANCE:
                _mark_overcharge(folder, plan_item, exc.cost_usd, agreed)
            raise PostImageError(f"The image provider failed: {exc}. Do not call again for this post unless "
                                 "the error says nothing was sent.", request_sent=exc.request_sent,
                                 cost_usd=exc.cost_usd) from None
        if made.cost_usd > agreed + PRICE_TOLERANCE:
            # Written first, before anything else can fail: from now on this run buys no image.
            _mark_overcharge(folder, plan_item, made.cost_usd, agreed)
        report_cost(made.cost_usd)  # paid: the provider's figure, else the configured estimate
        info = image_check(made.data)
        if info is None or min(info[1], info[2]) < MIN_SHORT_SIDE:
            what = ("not a complete PNG, JPEG or WebP file" if info is None else
                    f"{info[1]}x{info[2]} px, under {MIN_SHORT_SIDE} px on its short side")
            raise PostImageError(f"The provider returned an image that cannot be used ({what}). It was paid "
                                 "for once and is not kept.", request_sent=True, cost_usd=made.cost_usd)
        kind, width, height = info
        path = folder / f"{stem}{_EXTENSIONS[kind]}"
        _write(path, made.data)
        meta = {"plan_item": plan_item, "request": request, "model": made.model, "cost_usd": made.cost_usd,
                "cost_reported": made.cost_reported, "width": width, "height": height}
        _write(folder / f"{stem}.json", json.dumps(meta, ensure_ascii=False).encode("utf-8"))
        relative = path.relative_to(root).as_posix()
        attach(store, post, {"image_status": GENERATED, "image_path": relative, "image_request": request,
                             "image_model": made.model, "image_cost_usd": made.cost_usd, "image_note": ""})
        return f"Image saved for this post: {relative} ({width}x{height} px). The post is complete; stop."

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
