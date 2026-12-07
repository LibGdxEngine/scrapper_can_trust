"""The ad platforms the agent can operate. Add a platform = add one entry here.

Each entry becomes one operator subagent ("<key>-ads-operator"). The notes are
what an operator needs that it cannot read off the screen; ad managers change
often, so they describe traps and structure, not button positions.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Platform:
    key: str        # short name used in file names and tool calls, e.g. "meta"
    label: str      # how the platform is named to the human
    url: str        # where its ads manager opens
    domains: tuple  # the ads manager's hosts ("host" or "host/path"): files are uploaded only there
    structure: str  # the levels of a campaign, top to bottom
    notes: str      # traps and platform rules, in prompt form

    @property
    def operator(self) -> str:
        return f"{self.key}-ads-operator"


PLATFORMS = {p.key: p for p in (
    Platform(
        key="meta",
        label="Meta Ads (Facebook, Instagram)",
        url="https://adsmanager.facebook.com/",
        domains=("adsmanager.facebook.com", "business.facebook.com", "www.facebook.com/adsmanager"),
        structure="Campaign > Ad set > Ad",
        notes="""\
- New campaigns, ad sets and ads are saved as drafts. They only go live when
  the changes are published, so in BUILD and FIX mode you never publish.
- Budget sits either on the campaign (one shared budget) or on each ad set.
  Use the level the plan names, and never set both.
- Special Ad Categories (credit, employment, housing, social issues,
  elections or politics) are declared at campaign level. Declare only what
  /ads/request.md says; if the product may fall under one and the request
  does not say, stop and report it.
- Meta turns on automatic choices by default (for example Advantage+
  audience, Advantage+ placements, automatic creative enhancements). The
  plan says which to keep. List every one you see and its state in your log.
- Audience location has a "living in or recently in" style setting; set it
  as the plan says.
- An ad can use an existing page post or new media. New media comes from
  /assets/ (attach_file) or the account's media library.
- Changes to a campaign that was published before are kept as unpublished
  changes until they are published. In FIX mode leave them unpublished and
  say so in your log; MODE LAUNCH publishes them.""",
    ),
    Platform(
        key="tiktok",
        label="TikTok Ads",
        url="https://ads.tiktok.com/",
        domains=("ads.tiktok.com",),
        structure="Campaign > Ad group > Ad",
        notes="""\
- The final "Submit" in the creation flow sends the campaign to review and
  it runs once approved: that is the launch. In BUILD and FIX mode stop
  before it; if the flow offers to save or exit as a draft, use that.
- Budget and schedule sit on the ad group, or on the campaign when campaign
  budget optimisation is on. Use the level the plan names.
- TikTok may offer a simplified mode and a full (custom) mode. Use the one
  that exposes every setting in the plan, and name it in your log.
- Automatic options (automatic targeting, automated creative, placement
  expansion to partner apps) are often on by default. List each and its
  state in your log.
- Ads need a video or image and an identity (the TikTok account the ad runs
  as). Use the identity /ads/request.md names; never create a new one.""",
    ),
    Platform(
        key="google",
        label="Google Ads",
        url="https://ads.google.com/",
        domains=("ads.google.com",),
        structure="Campaign > Ad group > Ads, keywords and assets",
        notes="""\
- The creation flow keeps an unfinished campaign as a draft. The last step,
  publishing the campaign, is the launch: in BUILD and FIX mode stop on the
  review step.
- Search campaigns: check the network boxes (search partners, Display
  Network) against the plan; they are usually ticked by default.
- Keywords: enter each with the match type the plan gives (broad, "phrase",
  [exact]) and add the plan's negative keywords. Do not accept keyword or
  budget suggestions the plan does not list.
- Location has a "presence" versus "presence or interest" option; set it as
  the plan says.
- Bidding: use the strategy in the plan. Do not accept "recommended"
  changes to bidding, budget or targeting; list any the flow proposes.
- Auto-applied recommendations and automatically created assets: leave
  them as they are, and list their state in your log.
- Conversion tracking is account-level. Never create or edit conversion
  actions; if the plan needs one that is missing, report it.""",
    ),
    Platform(
        key="snapchat",
        label="Snapchat Ads",
        url="https://ads.snapchat.com/",
        domains=("ads.snapchat.com",),
        structure="Campaign > Ad set > Ad",
        notes="""\
- Use the full creation flow (not the quick, single-ad flow) so every
  setting in the plan is available, and name the flow in your log.
- The final publish step is the launch. In BUILD and FIX mode stop before
  it and save as a draft if the flow offers it.
- Budget and schedule sit on the ad set. Check the currency shown.
- Automatic options (auto-placement, audience expansion) are often on by
  default. List each and its state in your log.
- Ads run as a public profile. Use the profile /ads/request.md names;
  never create a new one.""",
    ),
    Platform(
        key="linkedin",
        label="LinkedIn Ads (Campaign Manager)",
        url="https://www.linkedin.com/campaignmanager/",
        domains=("www.linkedin.com/campaignmanager",),
        structure="Campaign group > Campaign > Ad",
        notes="""\
- A campaign is saved as a draft while you build it. Launching the campaign
  is the last step: in BUILD and FIX mode stop before it.
- Audience expansion and the LinkedIn Audience Network are usually on by
  default. Set each as the plan says and list its state in your log.
- Targeting uses job titles, functions, seniority, industries, company
  size and so on. Use exactly the facets in the plan; if a value does not
  exist in the picker, report it instead of choosing a similar one.
- LinkedIn shows a forecast and may warn that the audience is too small.
  Copy the forecast and any warning into your log.
- Bidding: use the strategy in the plan; note the suggested bid range you
  are shown.""",
    ),
    Platform(
        key="x",
        label="X Ads",
        url="https://ads.x.com/",
        domains=("ads.x.com", "ads.twitter.com"),
        structure="Campaign > Ad group > Ad",
        notes="""\
- Use the full campaign form, not the quick-promote flow, and name the flow
  in your log.
- The campaign can be saved as a draft. Launching the campaign is the last
  step: in BUILD and FIX mode stop before it.
- Budget: a campaign has a daily budget and an optional total budget; set
  both as the plan says.
- Ads are posts. Use only the existing posts the plan names. Never write
  or publish a post, not even an ad-only one: a post is public at once. If
  the plan needs a post that does not exist, report it; the human creates it.""",
    ),
)}
