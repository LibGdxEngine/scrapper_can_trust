"""Spec-only goal: short promo video (plan, M14).

A `map` goal over a content plan: one short video for each plan item whose
format is `short_video`. For each, a small agent writes a script and a
scene-by-scene prompt, and the run asks the video provider
(marketing/providers/video.py) to generate it. Video is the most expensive
thing a goal can buy, so the owner approves the count, the model and the
estimated cost before any model or provider call (`BeforeRun`). Nothing here
runs yet: `status="spec_only"`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from marketing.goals.criteria import (
    ExactPerParent,
    FileExists,
    LanguageMatches,
    NoBannedWords,
    NoPlaceholder,
    Record,
    RequiredFields,
    profile,
)
from marketing.goals.definitions._spec_only import text_of
from marketing.goals.spec import BeforeRun, GoalSpec, ItemSpec, Select, SelectionLookup
from marketing.providers.video import video_estimated_usd

ASPECT_RATIOS = ("9:16", "1:1", "16:9")
SHORT_VIDEO = "short_video"


class PromoVideoInputs(BaseModel):
    """What the owner asks for; also the future web form."""

    plan_run: int | None = Field(
        None, ge=1, title="Content plan",
        description="The number of the content plan to take the videos from. Empty: your latest "
            "finished plan.")
    plan_keys: list[str] = Field(
        default_factory=list, max_length=5, title="Which posts",
        description="Optional: the posts of the plan to make videos for (at most 5). Empty: every "
        "post of the "
                    "plan whose format is short video. Choose posts here to limit the cost.")
    seconds: int = Field(8, ge=4, le=30, title="Length (seconds)", description="How long each video "
        "is, 4 to 30 seconds.")
    aspect_ratio: str = Field(
        "9:16", title="Shape", description="One of: " + ", ".join(ASPECT_RATIOS) + ". 9:16 is for "
            "Reels and TikTok.",
        json_schema_extra={"enum": list(ASPECT_RATIOS)})


class PromoVideo(BaseModel):
    """One video. The field order is the CSV's column order."""

    model_config = ConfigDict(str_strip_whitespace=True)

    plan_item_key: str = Field(min_length=1, description="The key of the plan post this video belongs to.")
    script: str = Field(min_length=1, max_length=1500, description="What is said or shown as text, "
        "in the profile's language.")
    prompt: str = Field(min_length=1, max_length=2000, description="The scene description sent to "
        "the video model.")
    duration_seconds: int = Field(ge=1, le=60, description="The video's length in seconds.")
    aspect_ratio: str = Field(description="One of: " + ", ".join(ASPECT_RATIOS) + ".",
                              json_schema_extra={"enum": list(ASPECT_RATIOS)})
    video_path: str = Field("", max_length=300, description="The saved video file, inside the "
        "client folder.")
    video_model: str = Field("", max_length=200, description="The model that made the video.")
    video_cost_usd: float = Field(0, ge=0, description="What the provider charged, in US dollars.")


def short_video_post(record: Record, run_inputs: BaseModel, lookup: SelectionLookup) -> bool:
    """A plan item is a candidate only when its format is a short video."""
    return str(record.data.get("format", "")).lower() == SHORT_VIDEO


def promo_video_key(data: Mapping[str, Any]) -> str:
    """`<plan item key>`: one video per plan post, so a post is never paid for twice."""
    return text_of(data, "plan_item_key")


def video_cost(run_inputs: BaseModel, selection: Sequence[Record], profile_: Any) -> dict[str, Any]:
    """What the owner confirms before any video is generated: how many, which model, the most it "
        "can cost."""
    count = len(selection)
    each = video_estimated_usd()
    return {"videos": count, "model": os.getenv("VIDEO_MODEL", ""), "estimated_usd_each": each,
            "estimated_usd_total": round(count * each, 2),
            "seconds": getattr(run_inputs, "seconds", None)}


ITEM = ItemSpec(
    kind="promo_video",
    model=PromoVideo,
    key=promo_video_key,
    scope="run",
    parent_field="plan_item_key",
    complete_fields=("plan_item_key", "script", "prompt", "duration_seconds", "aspect_ratio", "video_path",
                     "video_model"),
    file_fields=("video_path",),
)

DONE = (
    ExactPerParent(n=1),
    RequiredFields(fields=ITEM.complete_fields),
    FileExists(field="video_path"),
    LanguageMatches(fields=("script",), language=profile("language")),
    NoBannedWords(fields=("script", "prompt"), words=profile("banned_words")),
    NoPlaceholder(fields=("script", "prompt")),
)

# First estimate: per video 1 model call to write ($0.03) and one provider
# call at video_estimated_usd (default $2.00, VIDEO_ESTIMATED_USD); 5 videos
# are $10.15. budget_usd $8 stops at four; the owner raises it by approval.
SPEC = GoalSpec(
    key="promo_video",
    title="Short promo video",
    description="Makes a short video for each video post in your content plan: a script, the scenes "
        "and the "
                "finished clip. You see the number of videos and the estimated cost before anything "
                    "is made.",
    inputs=PromoVideoInputs,
    executor="map",
    item=ITEM,
    done=DONE,
    max_steps=30,
    budget_usd=8.0,
    budget_step_usd=4.0,
    max_rounds=2,
    requires="content_plan",
    select=Select(goal="content_plan", kind="plan_item", predicate=short_video_post,
                  run_input="plan_run", keys_input="plan_keys"),
    model_role="writer",
    approval_points=(
        BeforeRun(name="confirm_video_cost",
                  question="Make these videos? Each costs about the amount shown, and the total can "
                  "be higher "
                           "if the provider charges more.",
                  payload=video_cost),
    ),
    lead_prompt=(
        "You make one short promo video for one post of the owner's content plan, for the business "
        "in the profile at the end of this prompt. From the post's topic, hook, call to action and "
        "visual idea, write a script and a scene-by-scene prompt for a video of the length and "
        "shape the owner chose. The video shows only what the profile and the post support: no "
        "invented products, prices, people or claims, and no text the owner did not approve. Then "
        "save the record with one save_promo_video call. Write "
        "the script in the profile's language."),
    record_prompt=(
        "Make the video for the plan post below. Use its hook, call to action and visual idea; keep the "
        "script within the length the owner chose."),
    status="spec_only",
    todo=(
        "1. Add the tool: a `generate_video` Toolbox tool with effect `spend` and a cost rule in "
        "Toolbox.COSTS that reserves video_estimated_usd() before the call and settles with the "
        "provider's reported cost (marketing/providers/video.py already does generation, polling "
        "and cost; the tool must save the file under the client folder and return its path, and a "
        "failed job is still charged: VideoJobFailed.cost_usd). tools=() until it exists. 2. "
        "Provider setup: VIDEO_PROVIDER (openrouter or fake, no default), VIDEO_MODEL (required for "
        "openrouter) and VIDEO_ESTIMATED_USD (default 2.00, the per-video estimate) in .env; the "
        "model must be priced in MARKETING_MODEL_PRICES for the script writer. No live video call "
        "has ever been made: there is no OPENROUTER_API_KEY in .env (BLOCKERS.md B2), so the "
        "adapter is tested only against a mock transport and its real price, polling time and file "
        "format are unknown. Make one paid call by hand before trusting the estimate. 3. Write the "
        "prompts (the two above are only statements of the job) and test them against a model. 4. "
        "Criteria that do not exist yet: a video header check (mp4 or webm, like ImageHeader for "
        "images) and a minimum duration. 5. The cap: `plan_keys` is the only way to limit the count "
        "(the selection takes every short_video post otherwise, the BeforeRun shows the number); a "
        "`max_videos` input needs a selection limit, which Select does not have. 6. Add an "
        "end-to-end test with VIDEO_PROVIDER=fake on a content plan, check that no provider call is "
        "made before the point is approved, then set status to ready."),
)
