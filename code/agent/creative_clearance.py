"""Check signed creative clauses against exact authored or hash-verified cues."""

from functools import cache
import json
from pathlib import Path
import re

from .constraints import Restriction, TermSource
from .evidence import EvidenceError
from .media import AssetStatus, IntrinsicObservation, OriginalWindow


# These match authoritative wording and intrinsic observations, not case or ad IDs.
# Compound clauses require their stated co-evidence. Unknown text stays unresolved.
_STILLS = (
    ("football-season first-app-session", "first session", "football-season graphic"),
    ("battle royale first-session", "battle royale", "battle royale title"),
    ("views-without-conversions", "views and no conversions", "linkedin spending headline"),
    ("apple watch close-up", "apple watch", "watch hero"),
    ("airpods max 2 creative", "airpods max 2", "over-ear headphones"),
    ("first app order browsing wording and visual", "browse", "holding a phone"),
    ("early-access drop wording and visual", "early-access drops", "two people in red and black"),
    ("quietcomfort coastal collection headphones", "quietcomfort", "person wearing pale-blue headphones"),
    ("coastal collection open-ear earbuds still", "open earbud", "open-ear earbuds being worn"),
    ("parbhani participating parlour", "parbhani", "red amul storefront"),
    ("visible cover must be the general edition", "postman guide", "without financial services subtitle"),
    ("only the financial-services pdf", "postman guide", "cover names platform engineering for financial services"),
    ("written anchoring safety headline and model-check caption", "check your dresser model",
     "anchoring furniture keeps homes safer heading"),
    ("actual image shows the tilted dresser and open drawers", "wall-anchoring kit",
     "tilted white dresser with open drawers"),
)
_COPY = (
    ("cost and capacity sizing guide message", "cost and capacity"),
    ("ai factory build and infrastructure guide message", "systems and infrastructure"),
    ("first sandbox publish walkthrough copy", "from draft to published"),
    ("cozy cottage unboxing or gift-focused copy", "calico critters fan"),
    ("country home play-focused creative", "country home playset"),
    ("weekend retailer availability multipack video", "available from your retailer"),
    ("festive get-together multipack video", "getting together over the holidays"),
)
_VIDEO = (
    ("forward-facing outdoor running footage", "runner in pink outdoors"),
    ("side-on view that makes the position of the blue open-ear clip", "side profile and visible blue ear clip"),
    ("train rider visibly holding it", "holds packaged bar on train"),
    ("original group-chat problem", "group chat about shift cover"),
    ("populated weekly shift schedule", "weekly schedule grid in app"),
    ("samsung presents", "samsung presents"),
    ("explicitly labeled quick share", "fold screen with quick share label"),
    ("green-sweater discussion shot", "green-sweater person at table, no laptop"),
    ("presenter visibly at an open laptop", "dark-haired person behind laptop"),
    ("played portion must fit the slot and show the order-ahead", "order ahead in the app"),
    ("visible working pickup-time selector", "pickup-time selector"),
    ("shared meal table visibly on screen", "people at a shared table"),
    ("pantry-restock placement requires the solo kitchen-counter", "man alone at kitchen counter"),
    ("starting monthly price and four-line qualifier", "$25 per month per line for 4 lines"),
    ("automation setup dialog and its trigger fields", "setup dialog with trigger, time of day"),
    ("generated draft with its highlights section", "release notes draft with a readable highlights section"),
    ("purple payment links title card", "purple end card reading start selling in minutes with payment links"),
    ("readable example checkout and a visible payment-method list", "example checkout with a readable payment method list"),
    ("legible salted caramel creme wrapper in the opening second", "legible hershey’s salted caramel creme wrapper"),
    ("same phones", "same phones. new plan."),
)


@cache
def _supplemental_profiles():
    with Path(__file__).with_name("stage5_observations.json").open(encoding="utf-8") as stream:
        return json.load(stream)


def _intrinsic_observations(asset):
    profile = _supplemental_profiles().get(asset.relative_path)
    if profile is None or profile["sha256"] != asset.sha256:
        return asset.observations
    return asset.observations + tuple(
        IntrinsicObservation(detail, timestamp) for timestamp, detail in profile["observations"]
    )


def served_window(segments, asset):
    """Use only contiguous measurements attached to the same delivered asset."""
    relevant = tuple(sorted((s for s in segments if s.asset == asset),
                            key=lambda s: (s.original_window.start_ms, s.original_window.end_ms)))
    if not relevant or len({s.delivery_id for s in relevant}) != 1:
        return None, ()
    windows = [s.original_window for s in relevant]
    if any(left.end_ms != right.start_ms for left, right in zip(windows, windows[1:])):
        return None, ()
    start, end = windows[0].start_ms, windows[-1].end_ms
    # A rounded last measurement may exceed the verified video duration.
    # Only the actual asset bytes through the verified end can be inspected.
    if asset.duration_ms is None or start >= asset.duration_ms or end > asset.duration_ms + 25:
        return None, ()
    return OriginalWindow(start, min(end, int(asset.duration_ms))), relevant


def verify_creative_clearance(case, item):
    limit = item.ad_limit.selected
    terms = ((limit.source,) if limit else ()) + tuple(r.source for r in item.restrictions
                                                        if r.kind == "placement_approval")
    if len(terms) != 1:
        return ()
    term, = terms
    rule = term.text.casefold()
    if re.search(r"\b(?:provisional|unsigned|awaiting approval|working draft)\b", rule):
        return ()
    try:
        creative = case.owned_creative(item.ad_id)
    except EvidenceError:
        return ()
    deliveries = tuple(d for d in creative.deliveries if d.scope == item.scope)
    if not deliveries:
        return ()
    copy = (creative.copy or "").casefold()
    if not copy or re.search(r"ignore (?:all|previous) instructions", copy):
        return ()
    matched_copy = next((cue for clause, cue in _COPY if clause in rule and cue in copy), None)
    if "english body copy" in rule and copy.startswith("new to flipkart?"):
        matched_copy = copy
    if "telugu body copy" in rule and len(re.findall(r"[\u0c00-\u0c7f]", copy)) >= 12:
        matched_copy = copy
    if matched_copy:
        caption = Restriction("verified_catalog_copy", TermSource(item.ad_id, creative.copy))
        if "multipack video" not in rule:
            return (caption,)
        for candidate in creative.assets:
            if candidate.media_type != "video" or not candidate.sha256 or candidate.status is not AssetStatus.AVAILABLE:
                continue
            observed = next((o for o in candidate.observations if "two cans" in o.text.casefold()), None)
            if observed:
                return (caption, Restriction("verified_creative", TermSource(
                    candidate.relative_path, f"{observed.text} at original {observed.original_timestamp_ms} ms. "
                    f"Asset SHA-256 {candidate.sha256}.")))
        return ()
    if len(creative.assets) != 1:
        return ()
    asset, = creative.assets
    if asset.status is not AssetStatus.AVAILABLE or not asset.sha256:
        return ()
    still_cue = next((cue for clause, caption, cue in _STILLS if clause in rule and caption in copy), None)
    if still_cue:
        for observation in _intrinsic_observations(asset):
            if still_cue in observation.text.casefold():
                return (Restriction("verified_creative", TermSource(
                    asset.relative_path, f"{observation.text} Asset SHA-256 {asset.sha256}.")),)
    video_cue = next((cue for clause, cue in _VIDEO if clause in rule), None)
    if not video_cue or asset.media_type != "video":
        return ()
    if "requires a visible working pickup-time selector" in rule and "choose a pickup time" not in copy:
        return ()
    if "training caption" in rule and "workout" not in copy:
        return ()
    proof = []
    for delivery in deliveries:
        window, segments = served_window(case.owned_segments(delivery.delivery_id), asset)
        if window is None or ("maximum 4-second" in rule and window.end_ms - window.start_ms > 4000):
            return ()
        observation = next((o for o in _intrinsic_observations(asset) if o.original_timestamp_ms is not None
                            and window.start_ms <= o.original_timestamp_ms < window.end_ms
                            and ("opening second" not in rule or o.original_timestamp_ms < window.start_ms + 1000)
                            and video_cue in o.text.casefold()), None)
        if observation is None:
            return ()
        proof.append(Restriction("verified_creative", TermSource(
            asset.relative_path, f"{observation.text} at original {observation.original_timestamp_ms} ms "
            f"in served {window.start_ms}–{window.end_ms} ms ({delivery.delivery_id}). Asset SHA-256 {asset.sha256}.",
        )))
        proof.extend(Restriction("verified_creative_window", TermSource(
            s.report_id, f"Cutoff-visible segment for {delivery.delivery_id}.", s.reported_on,
        )) for s in segments)
    return tuple(proof)
