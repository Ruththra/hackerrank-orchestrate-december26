"""Analyze released ad assets and cutoff-bound creative evidence."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import hashlib
import json
import re
import sqlite3
import subprocess
import unicodedata

from data_relationships import COMPARISON, LIMIT_VERSIONS, PEERS, PEER_REPORTS, SAFE, VIDEO, bootstrap
from data_quality import group, read_csv

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "dataset"
OUTPUT = ROOT / "analysis/outputs/creative_analysis.json"

CASE_SIGNALS = {
    "visual": r"\b(?:image|still|artwork|visual|thumbnail|storefront|poster|cover|crop|render|product shot)\b",
    "video_timing": r"\b(?:video|clip|cut|footage|playback|time ?stamp|first seconds?|opener|shot)\b",
    "copy_or_cta": r"\b(?:copy|cta|caption|headline|first line|opening line|wording|language|message|button)\b",
    "spoken_or_silent_context": r"\b(?:audio|sound|voice[\s-]?over|spoken|dialogue|silent)\b",
    "creative_interpretation": r"\b(?:creative|edit|asset|attachment|presentation|served cut)\b",
    "peer_context": r"\b(?:peer|competitor|benchmark)\b",
}

COMMERCIAL_CUES = re.compile(r"(?:[$£₹€]\s*\d+(?:[,.]\d+)*|\d+(?:\.\d+)?\s*%|\b(?:free|discount|credit|trade[- ]in)\b)", re.I)
MEDIA_PROBE = ("ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json")
AUDIO_LEVEL = ("ffmpeg", "-hide_banner", "-nostats", "-i")

FOCUSED_REVIEWS = (
    (("case_127", "case_612"), "Same AT&T master. ad_196 is unpriced in the reviewed 1.7–5.4 s excerpt; ad_197 shows $25 and four lines in 7.2–11.6 s. Catalog CTA also changes. The unpriced and priced clearances differ."),
    (("case_126", "case_228"), "Same Lovable master. ad_199 serves the group-chat problem and typed request; ad_198 serves the populated schedule grid. Clearance asks for problem first in case_126 and results in case_228."),
    (("case_249", "case_394"), "Same Starbucks master. ad_192 shows order-ahead by 3.432 s in a 3.9 s window. ad_193 also shows the time selector in the extended window. The catalog CTA changes with the window; the two placements have different clearance."),
    (("case_246", "case_379"), "Cursor ad_206 shows a green-sweater interview angle without a laptop in sampled frames. ad_207 opens on a presenter behind an open laptop. Cut and CTA differ. Spoken wording is unverified."),
    (("case_268", "case_627"), "Same release-notes master. At 4.520 s, ad_202 shows the New automation modal with trigger, time, and weekday fields. At 11.252 s, ad_203 shows a release-notes draft with a legible Highlights heading in a magnified frame."),
    (("case_71", "case_192"), "Same JBL training master. ad_200 shows a wider outdoor running shot. ad_201 shows an ear clip in side profile at 33.832 s. Match the differing wider-context or fit clearance to the corresponding case."),
    (("case_216", "case_456"), "Same Samsung Quick Share master. ad_195 shows conversational framing. ad_194 includes a phone screen explicitly labeled Quick Share at 9.984 s."),
    (("case_376", "case_536"), "Stripe ad_205 shows checkout and a payment-method list in the served window. ad_204 shows a purple Payment Links title card. CTA also differs; actual landing URL or mode cannot be observed from the pixels."),
    (("case_391", "case_435"), "At identical 4.9–10.5 s bounds, ad_221 shows a shared food table and ad_220 shows individual counter/table shots. A shared opening in the masters does not establish identical served footage."),
    (("case_86", "case_397"), "Hershey's ad_208 shows a train commuter holding the bar. ad_209 foregrounds the pack; Salted Caramel Creme is readable in the original-size 0.372 s frame. The cuts vary framing and the prominence of the readable flavor label."),
    (("case_78", "case_588"), "Nike ad_219 shows the white upper and contrasting swoosh. ad_218 shows the black shoe. The paired cases have opposing SKU clearances."),
    (("case_93", "case_454"), "Apple ad_214 is the dark render and ad_215 the light silver render. The paired cases require different finishes. Do not derive the trade-in eligibility rule from the filename."),
    (("case_305", "case_409"), "IKEA ad_213 shows the written safety headline and a family/drill scene. ad_212 shows the tilted dresser with open drawers and lacks the headline in that still."),
    (("case_241", "case_579"), "Postman ad_211 shows the general engineering cover; ad_210 shows the Financial Services cover. The recorded handoff says the destination also differed, so this is not a cover-only treatment. The URL was not independently inspected."),
    (("case_388", "case_455"), "Flipkart ad_216 has English body copy and ad_217 Telugu body copy. The image and English Shop Now button are shared. Match body copy to the case-specific approval, separate from the audience locale."),
    (("case_638", "case_639"), "Both Amul variants show the same asset with a Sambhajinagar address despite the Panchvati caption. The inspected top 456 of 600 rows remove the address while retaining the hero and slogan. case_638 permits that crop; case_639 requires the full original."),
    (("case_237",), "At 0.800 s the ad_23 graphic master visibly carries the free-gift promise and Search Cadbury Secret Santa. Its decoded signed-16 PCM samples are all zero. ad_21 has a booth/performer treatment; the graphic requirement is case-specific."),
    (("case_34",), "The pickup selector appears in the measured 4.0–7.8 s interval. Segment 473 has 29 clicks per 549 starts; segment 443 has 7 per 980. This supports testing an opener and does not establish a lift in qualifying orders."),
    (("case_01",), "Boston video ad_13 and attachment-free ad_12 are compared with the same caption and CTA. At $72 each, the video has 12 qualifying orders and 3/25 uninstalls; text has eight and 1/25. The tested attachment result is tied to Boston."),
    (("case_32",), "The tested stills differ in both cup composition and depicted flavor. Follow the actual ad paths and test records; three same-number preview files across the two multi-image sequences are byte-identical and are not a substitute for those served stills."),
    (("case_596",), "The delivered ads show copy-layer differences, but the refill audit explicitly fails to clear household overlap and describes opt-in response selection. Do not pool the treatment deliveries as independent evidence."),
    (("case_33",), "Meesho assets are peer context. Use a relevant caption/offer as a test hypothesis only; the worked evidence treats the free-delivery line and separate first-order discount as confounded."),
)


def ratio(numerator, denominator):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return str((Decimal(numerator) * 100 / denominator).quantize(Decimal("0.000001")))


def measure_asset(path):
    relative = path.relative_to(DATASET).as_posix()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    is_video = path.suffix == ".mp4"
    visual = VIDEO_OBSERVATIONS[relative] if is_video else STILL_OBSERVATIONS[relative]
    assert digest == visual["sha256"], f"Review visual notes again after asset changes: {relative}"
    data = json.loads(subprocess.check_output([*MEDIA_PROBE, str(path)]))
    stream = next(s for s in data["streams"] if s["codec_type"] == "video")
    audio = [s for s in data["streams"] if s["codec_type"] == "audio"]
    width, height = stream["width"], stream["height"]
    pixels = Fraction(width, height)
    frame_rate = Fraction(stream["avg_frame_rate"]) if is_video and stream["avg_frame_rate"] != "0/0" else None
    # Source offsets are compared to the video stream, not padded audio/container duration.
    duration = stream.get("duration") if is_video else None
    peak = None
    pcm_all_zero = None
    if audio:
        check = subprocess.run([*AUDIO_LEVEL, str(path), "-map", "0:a:0", "-af", "volumedetect",
                                "-vn", "-f", "null", "-"], capture_output=True, check=True, text=True)
        match = re.search(r"max_volume:\s+(-?[\d.]+) dB", check.stderr)
        peak = match[1] if match else None
        if peak is not None and Decimal(peak) <= -90:
            pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
                                           "-vn", "-f", "s16le", "-acodec", "pcm_s16le", "-"])
            pcm_all_zero = bool(pcm) and not any(pcm)
    return relative, {
        "sha256": digest, "size_bytes": path.stat().st_size, "media_format": path.suffix[1:],
        "width_px": width, "height_px": height,
        "pixel_aspect_width_to_height": f"{pixels.numerator}:{pixels.denominator}",
        "display_aspect_ratio_probe": stream.get("display_aspect_ratio"),
        "sample_aspect_ratio_probe": stream.get("sample_aspect_ratio"),
        "video_stream_duration_s": duration,
        "container_duration_s": data["format"].get("duration") if is_video else None,
        "average_fps_rational": str(frame_rate) if frame_rate is not None else None,
        "video_or_image_codec": stream.get("codec_name"),
        "audio_streams": [{k: a.get(k) for k in ("codec_name", "sample_rate", "channels")} for a in audio],
        "first_audio_track_peak_dbfs": peak,
        "first_audio_track_pcm_s16le_all_zero_if_checked": pcm_all_zero,
        "audio_review": "track_measured_speech_unverified" if audio else "no_audio_stream",
        "subtitle_stream_count": sum(s["codec_type"] == "subtitle" for s in data["streams"]),
        "visual_review": "sampled_frames" if is_video else "still_reviewed",
        "visual": {k: v for k, v in visual.items() if k != "sha256"},
    }


def classify_script(copy):
    names = ("LATIN", "TELUGU", "DEVANAGARI", "HANGUL", "HIRAGANA", "KATAKANA", "CJK")
    counters = Counter(name for c in copy or "" if c.isalpha()
                       for name in names if unicodedata.name(c, "").startswith(name))
    return dict(sorted(counters.items()))


def catalog_profile(rows, assets, primary_delivery, peer_deliveries):
    entries = {}
    examples = group(primary_delivery, "ad_id")
    peer_examples = group(peer_deliveries, "ad_id")
    for ad in rows:
        identity = ad["ad_id"]
        media = ad["media_path"].splitlines()
        entries[identity] = {
            "ad_id": identity, "campaign_id": ad["campaign_id"], "source": ad["ad_source"],
            "brand": ad["brand"], "copy": ad["ad_copy"], "cta_label": ad["cta"],
            "script_character_counts": classify_script(ad["ad_copy"]),
            "literal_commercial_cues": COMMERCIAL_CUES.findall(ad["ad_copy"] or ""),
            "media": [{"sequence_position": pos, "path": p, "sha256": assets[p]["sha256"],
                       "description": assets[p]["visual"]}
                      for pos, p in enumerate(media, 1)],
            "delivery_evidence_type": "case_linked_client" if ad["ad_source"] == "campaign" else "peer_candidate_only",
            "cases_with_visible_delivery_or_peer_candidate": sorted({
                r["case_id"] for r in examples.get((identity,), []) + peer_examples.get((identity,), [])
            }),
        }
    return entries


def segment_profile(rows, safe, entries, assets):
    deliveries = {r["delivery_id"]: r for r in safe}
    results = {}
    for r in rows:
        d = deliveries[r["delivery_id"]]
        media = entries[d["ad_id"]]["media"]
        options = [entry["path"] for entry in media if assets[entry["path"]]["visual_review"] == "sampled_frames"]
        path = options[0] if len(options) == 1 else None
        delta = (Decimal(r["segment_end_ms"]) - Decimal(assets[path]["video_stream_duration_s"]) * 1000
                 if path and assets[path]["video_stream_duration_s"] else None)
        start, end = r["playbacks_at_start"], r["playbacks_at_end"]
        results[r["segment_report_id"]] = {
            **r, "ad_id": d["ad_id"], "scope_id": d["scope_id"], "as_of": d["as_of"],
            "original_video_path": path, "duration_overrun_ms_if_positive": str(max(delta, 0)) if delta is not None else None,
            "playbacks_lost": start - end, "retention_percent": ratio(end, start),
            "drop_off_percent": ratio(start - end, start),
            "cta_clicks_per_100_segment_starts": ratio(r["cta_clicks"], start),
        }
    return results


def inspect_comparison(members, safe_by_delivery, entries, segment_groups, scopes, limits):
    arms = defaultdict(list)
    for row in members:
        d = safe_by_delivery[row["delivery_id"]]
        ad = entries[row["ad_id"]]
        segments = segment_groups.get((d["delivery_id"],), [])
        windows = [(s["segment_start_ms"], s["segment_end_ms"]) for s in segments]
        bounds = (min(a for a, b in windows), max(b for a, b in windows)) if windows else None
        paths = [x["path"] for x in ad["media"]]
        targeted = WINDOW_OBSERVATIONS.get((paths[0], *bounds)) if len(paths) == 1 and bounds else None
        arms[row["arm_id"]].append({
            **row, "delivery_date": d["delivery_date"], "placement_dimensions": {
                k: scopes[d["scope_id"]][k] for k in (
                    "country", "region", "audience", "platform", "channel", "device", "os", "language", "age_band",
                )
            }, "cta_label": ad["cta_label"], "copy": ad["copy"], "media": paths,
            "ordered_asset_hashes": [x["sha256"] for x in ad["media"]],
            "visible_segment_ids": [s["segment_report_id"] for s in segments],
            "reported_segments_ms": windows, "reported_interval_envelope_ms": bounds,
            "targeted_frame_observation": targeted,
            "outcome_report": {"id": d["outcome_id"], "published_on": d["outcome_reported_on"],
                               "count": d["outcomes"], "settles_on": d["outcome_settles_on"],
                               "definition": d["measurement_definition"]},
            "secondary_report": {"id": d["secondary_id"], "published_on": d["secondary_reported_on"],
                                 "numerator": d["numerator"], "denominator": d["denominator"],
                                 "settles_on": d["secondary_settles_on"], "window_days": d["window_days"]},
            "historical_spend_cents": d["spend_cents"],
            "visible_limit_ids_on_scope_ad": [r["limit_id"] for r in limits.get((row["case_id"], row["scope_id"], row["ad_id"]), [])],
        })

    def arm_values(function):
        return {frozenset(function(r) for r in deliveries) for deliveries in arms.values()}

    difference = {
        "copy": len(arm_values(lambda r: r["copy"])) > 1,
        "cta_raw": len(arm_values(lambda r: r["cta_label"])) > 1,
        "cta_after_casefold_and_outer_whitespace": len(arm_values(
            lambda r: None if r["cta_label"] is None else r["cta_label"].casefold().strip()
        )) > 1,
        "ordered_asset_path": len(arm_values(lambda r: tuple(r["media"]))) > 1,
        "ordered_asset_content": len(arm_values(lambda r: tuple(r["ordered_asset_hashes"]))) > 1,
        "reported_window_envelope": len(arm_values(lambda r: r["reported_interval_envelope_ms"])) > 1,
        "delivery_date": len(arm_values(lambda r: r["delivery_date"])) > 1,
        "scope_dimensions": [
            dimension for dimension in next(iter(arms.values()))[0]["placement_dimensions"]
            if len(arm_values(lambda r: r["placement_dimensions"][dimension])) > 1
        ],
    }
    observed_layers = [
        field for field in ("copy", "cta_after_casefold_and_outer_whitespace", "ordered_asset_content")
        if difference[field]
    ]
    all_members = [r for x in arms.values() for r in x]
    known_coverage = all(r["reported_interval_envelope_ms"] for r in all_members)
    if known_coverage and difference["reported_window_envelope"]:
        observed_layers.append("reported_window_envelope")
    design_text = " ".join(r["assignment_method"] + " " + r["changed_element"] + " " + r["held_fixed"] for r in members)
    review_flags = []
    if len(observed_layers) > 1:
        review_flags.append("multiple_observed_creative_layers_differ")
    if difference["scope_dimensions"]:
        review_flags.append("scope_dimensions_differ")
    if difference["delivery_date"]:
        review_flags.append("delivery_dates_differ")
    if re.search(r"cannot clear household overlap|already exposed|opt-in reminder", design_text, re.I):
        review_flags.append("assignment_overlap_or_selection_explicit")
    if re.search(r"traffic handoff|different advertised|destination|offer changed|cup count|composition", design_text, re.I):
        review_flags.append("design_text_mentions_possible_additional_change_or_control")
    if any(len(v) > 1 for v in arms.values()):
        review_flags.append("multiple_deliveries_require_assignment_and_overlap_audit")
    stated_cta_change = bool(re.search(r"CTA changed|CTA difference|button changed|different CTA", design_text, re.I))
    creative_claim = {
        "stated_cta_change_cue": stated_cta_change,
        "observed_catalog_cta_change": difference["cta_after_casefold_and_outer_whitespace"],
        "review_status": "no explicit CTA cue matched" if not stated_cta_change else
        "catalog corroborates cue" if difference["cta_after_casefold_and_outer_whitespace"] else
        "cue needs manual review",
    }
    if "assignment_overlap_or_selection_explicit" in review_flags:
        attribution = "design_text_explicitly_flags_selection_or_overlap"
    elif len(observed_layers) > 1 or difference["scope_dimensions"]:
        attribution = "multiple_fields_or_scopes_differ_isolation_unestablished"
    elif any(len(v) > 1 for v in arms.values()):
        attribution = "one_observed_layer_audit_assignment_before_pooling"
    else:
        attribution = "one_observed_layer_check_semantic_changes_and_controls"
    return {
        "case_id": members[0]["case_id"], "arms": dict(arms), "arm_differences": difference,
        "observed_differing_creative_layers": observed_layers, "review_flags": review_flags,
        "design_vs_delivered_check": creative_claim,
        "causal_review": attribution,
    }


def case_evidence(requests, facts, rows, ads, segments, comparisons):
    by_case = group(rows["visible_deliveries"], "case_id")
    limit_groups = group(rows["visible_limit_versions"], "case_id")
    peer_groups = group(rows["peer_candidates"], "case_id")
    peer_reports = group(rows["peer_reports"], "case_id")
    comparison_groups = group(
        [{"comparison_id": k, **v} for k, v in comparisons.items()], "case_id"
    )
    segment_cases = group(segments.values(), "case_id")
    _, worked = read_csv("sample_output.csv")
    worked_by_case = {r["case_id"]: json.loads(r["creative_recommendations_json"]) for r in worked}
    results = {}
    for case, request in sorted(requests.items()):
        cutoff = request["as_of"]
        question = request["question"]
        kinds = [label for label, pattern in CASE_SIGNALS.items() if re.search(pattern, question, re.I)]
        assert all(s["reported_on"] <= cutoff for s in segment_cases.get((case,), []))
        peers = peer_groups.get((case,), [])
        direct = [
            {"ad_id": r["ad_id"], "scope_id": r["scope_id"], "delivery_id": r["delivery_id"],
             "delivery_date": r["delivery_date"], "scope_eligible": r["eligible"],
             "outcome_report_id": r["outcome_id"], "secondary_report_id": r["secondary_id"],
             "media": [x["path"] for x in ads[r["ad_id"]]["media"]]}
            for r in by_case.get((case,), [])
        ]
        applicable = []
        for limits in group(limit_groups.get((case,), []), "scope_id", "ad_id").values():
            candidates = [r for r in limits if r["effective_on"] <= cutoff]
            if candidates:
                applicable.append(max(candidates, key=lambda r: (r["effective_on"], r["reported_on"])))
        comparison_rows = comparison_groups.get((case,), [])
        available_ids = {r[key] for r in direct for key in
                         ("ad_id", "delivery_id", "scope_id", "outcome_report_id", "secondary_report_id")}
        available_ids.update(r["delivery_id"] for r in peers)
        available_ids.update(r["ad_id"] for r in peers)
        available_ids.update(r["limit_id"] for r in applicable)
        available_ids.update(s["segment_report_id"] for s in segment_cases.get((case,), []))
        available_ids.update(r["report_id"] for r in peer_reports.get((case,), []))
        available_ids.update(r["comparison_id"] for r in comparison_rows)
        referenced = sorted(set(re.findall(
            r"\b(?:ad|delivery|scope|ab-test|ad-limit|video-segment|outcome-report|secondary-report)_\d+\b", question
        )))
        results[case] = {
            "subset": facts[case]["subset"], "campaign_id": request["campaign_id"], "as_of": cutoff,
            "question": question, "creative_language_signals": kinds,
            "observed_comparison_ids": [r["comparison_id"] for r in comparison_rows],
            "visible_delivery_candidates": direct,
            "visible_segment_report_ids": [s["segment_report_id"] for s in segment_cases.get((case,), [])],
            "applicable_on_cutoff_limit_candidates": [{
                key: r[key] for key in ("limit_id", "ad_id", "scope_id", "reported_on", "effective_on", "reason")
            } for r in applicable],
            "peer_candidates": peers,
            "peer_visible_report_refs": peer_reports.get((case,), []),
            "worked_creative": worked_by_case.get(case, []),
            "focused_interpretation": [note for selected_cases, note in FOCUSED_REVIEWS if case in selected_cases],
            "literal_request_ids": referenced,
            "literal_ids_outside_selected_evidence": [identity for identity in referenced if identity not in available_ids],
        }
    return results


def main():
    sql = {
        "catalog": "SELECT * FROM ads.ads ORDER BY ad_id",
        "scopes": "SELECT * FROM case_scopes.case_scopes ORDER BY scope_id",
        "visible_deliveries": SAFE, "visible_limit_versions": LIMIT_VERSIONS,
        "visible_segments": VIDEO, "visible_comparisons": COMPARISON,
        "peer_candidates": PEERS, "peer_reports": PEER_REPORTS,
    }
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.row_factory = sqlite3.Row
        requests, _, facts = bootstrap(db)
        rows = {key: [dict(r) for r in db.execute(query)] for key, query in sql.items()}
    paths = sorted(p for p in (DATASET / "media").rglob("*") if p.is_file())
    with ThreadPoolExecutor(max_workers=4) as pool:
        assets = dict(pool.map(measure_asset, paths))
    ads = catalog_profile(rows["catalog"], assets, rows["visible_deliveries"], rows["peer_candidates"])
    catalog_paths = {entry["path"] for ad in ads.values() for entry in ad["media"]}
    assert catalog_paths == set(assets)
    segments = segment_profile(rows["visible_segments"], rows["visible_deliveries"], ads, assets)
    segment_groups = group(segments.values(), "delivery_id")
    deliveries = {r["delivery_id"]: r for r in rows["visible_deliveries"]}
    scopes = {r["scope_id"]: r for r in rows["scopes"]}
    limits = group(rows["visible_limit_versions"], "case_id", "scope_id", "ad_id")
    comparisons = {
        comparison[0]: inspect_comparison(members, deliveries, ads, segment_groups, scopes, limits)
        for comparison, members in sorted(group(rows["visible_comparisons"], "comparison_id").items())
    }
    cases = case_evidence(requests, facts, rows, ads, segments, comparisons)
    for comparison in comparisons.values():
        comparison["focused_design_and_payload_review"] = cases[comparison["case_id"]]["focused_interpretation"]
    assert len(ads) == 221 and len(assets) == 88 and len(segments) == 594
    assert len(comparisons) == 98 and len(cases) == 537
    observed_windows = {
        (r["media"][0], *r["reported_interval_envelope_ms"])
        for comparison in comparisons.values() for arm in comparison["arms"].values() for r in arm
        if r["targeted_frame_observation"] is not None
    }
    assert observed_windows == set(WINDOW_OBSERVATIONS), "Recorded windows differ from inspected windows"
    result = {
        "ads": ads, "assets": assets, "video_segments": segments,
        "comparisons": comparisons, "cases": cases,
        "summary": {
            "catalog_by_source": dict(Counter(a["source"] for a in ads.values())),
            "media_by_format": dict(Counter(a["media_format"] for a in assets.values())),
            "ordered_media_references": sum(len(a["media"]) for a in ads.values()),
            "distinct_content_hashes": len({a["sha256"] for a in assets.values()}),
            "comparison_review_flags": dict(Counter(f for t in comparisons.values() for f in t["review_flags"])),
            "case_signal_counts": dict(Counter(s for c in cases.values() for s in c["creative_language_signals"])),
            "comparison_frame_windows_inspected": len(observed_windows),
            "focused_case_reviews": sum(bool(c["focused_interpretation"]) for c in cases.values()),
            "catalog_video_frames_inspected": sum(len(a["visual"].get("samples_ms", [])) for a in assets.values()),
            "spoken_content_review": "Cursor sample audio was delivered by the video tool but unavailable to this model; speech is unverified for all masters.",
        },
        "execution": {
            "media_probe": list(MEDIA_PROBE),
            "audio_peak": {"prefix": list(AUDIO_LEVEL), "suffix": ["-map", "0:a:0", "-af", "volumedetect",
                                                                 "-vn", "-f", "null", "-"]},
            "quiet_audio_confirmation": ["ffmpeg", "-v", "error", "-i", "<media_path>", "-map", "0:a:0",
                                         "-vn", "-f", "s16le", "-acodec", "pcm_s16le", "-"],
            "frame_sampling": {
                "method": "FFmpeg accurate input seek to each sample request, decode first video frame at or after seek.",
                "template": ["ffmpeg", "-v", "error", "-ss", "<sample_seconds>", "-i", "<media_path>",
                             "-frames:v", "1", "-vf", "scale=320:220:force_original_aspect_ratio=decrease",
                             "-threads", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                "overview": "4%, 32%, 62%, 88% of FFprobe video-stream duration, rounded to milliseconds",
                "comparison_windows": "12%, 52%, 88% within each recorded interval envelope, rounded to milliseconds",
            },
            "sql": {name: {"query": query.strip(), "row_count": len(rows[name])} for name, query in sql.items()},
        },
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(result, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write("\n")
    print(f"Wrote {len(ads)} ads, {len(assets)} assets, {len(segments)} segments and {len(comparisons)} comparisons")



STILL_OBSERVATIONS = {'media/amul/nashik-scooping-parlour-1931441694681199.jpg': {'sha256': '2ac05aa5357c7cbc24c51e39e489ca95f87fa4299b39242773f5fce6fa94cf84',
                                                             'observations': 'Storefront under a blue Amul '
                                                                             'sign; slogan says favourite '
                                                                             'flavours are closer. Lower '
                                                                             'address names Waluj Mahanagar, '
                                                                             'Sambhajinagar, Maharashtra '
                                                                             '431136; full image is 480×600 '
                                                                             'and the visually checked top 456 '
                                                                             'rows omit that address.',
                                                             'tags': ['storefront', 'address', 'headline']},
 'media/amul/parbhani-parlour-1705825387657865.jpg': {'sha256': '9c4da10e0beca1b0b9a2e599e97571a2522e463030147905b445d904bdb1e0ec',
                                                      'observations': 'Red Amul storefront graphic, map pin, '
                                                                      'opening announcement and lower red-dot '
                                                                      'decoration.',
                                                      'tags': ['storefront', 'map_pin', 'headline']},
 'media/anker-soundcore/aeroclip-open-ear-lifestyle-preview-1018299103893792.jpg': {'sha256': '97fc0040e019dde6053f5809e248de1be5fc3563eb7cf8f606527a2af0b54449',
                                                                                    'observations': 'Tight ear '
                                                                                                    'close-up '
                                                                                                    'with a '
                                                                                                    'flower-like '
                                                                                                    'accessory '
                                                                                                    'and a '
                                                                                                    'dark '
                                                                                                    'open-ear '
                                                                                                    'device.',
                                                                                    'tags': ['in_use',
                                                                                             'product_closeup']},
 'media/anker-soundcore/aeroclip-reviewer-call-clarity-preview-2595000334340609.jpg': {'sha256': 'd871dc58520cee09a5db94284bd8bab01f98e8884a62142641932dc3b0bfca68',
                                                                                       'observations': 'Person '
                                                                                                       'holds '
                                                                                                       'a '
                                                                                                       'small '
                                                                                                       'dark '
                                                                                                       'earpiece '
                                                                                                       'toward '
                                                                                                       'the '
                                                                                                       'camera.',
                                                                                       'tags': ['product_in_hand',
                                                                                                'person']},
 'media/apple/android-trade-in-1059952120380116.jpg': {'sha256': 'f0e7995f3fa212d1dbe2885fc8222d190445a6b52516460651399e0acfb32705',
                                                       'observations': 'Dark phone render showing back/cameras '
                                                                       'and front screen on white.',
                                                       'tags': ['product_render', 'dark_finish']},
 'media/apple/iphone-trade-in-1446205074020714.jpg': {'sha256': 'dfa18a3ed786bd348178ee9d297675d1d49fd56f2c39fdc5e79dc8c2d9e87291',
                                                      'observations': 'Light silver phone render showing '
                                                                      'back/cameras and front screen on white.',
                                                      'tags': ['product_render', 'light_finish']},
 'media/att/bring-your-phone-still-1448495016928983.jpg': {'sha256': 'c98aa2ebd9fec44106ddb0b71b151e803eb2f856af7aac38ce7a1b1c6343baea',
                                                           'observations': 'Blue AT&T rate card with hands '
                                                                           'holding phones and $25 per month '
                                                                           'per line for four lines in the '
                                                                           'hero.',
                                                           'tags': ['price_card', 'phone', 'line_count']},
 'media/best-buy/garmin-holiday-smartwatch-gift-2496253980905304.jpg': {'sha256': '10b79cc11851e39309cf8db67df3abeb926e9064dc9c4115307782921ade4d91',
                                                                        'observations': 'Smartwatch on a blue '
                                                                                        'and yellow background '
                                                                                        'with Save $250 text.',
                                                                        'tags': ['product_render', 'discount']},
 'media/bose/coastal-sport-open-earbuds-2400310990780695.jpg': {'sha256': 'f0a4bc247d0af219b41aa76311d3e308f0666a8fb0b948a66885bd867a777cd6',
                                                                'observations': 'Two stacked shots of blue '
                                                                                'open-ear earbuds being worn, '
                                                                                'with Flex a cool hue text.',
                                                                'tags': ['in_use', 'colorway', 'headline']},
 'media/chagee/tiramisu-teas-1-1714832280077078-01.jpg': {'sha256': '951577ec4a09c80896815c7ecc31426eec6dad24ec2edc789a2f4c88dbdb4578',
                                                          'observations': 'CHAGEE single plain tan drink in a '
                                                                          'photo with a separate textured '
                                                                          'ingredient inset.',
                                                          'tags': ['single_cup', 'food', 'product_still']},
 'media/chagee/tiramisu-teas-1-1714832280077078-02.jpg': {'sha256': 'bc48b62056e162a1f0544210309bbb1f4ee10de0aa98268d96493ab2a8e10dac',
                                                          'observations': 'CHAGEE two green/tan cups in one '
                                                                          'photo with handwritten-style '
                                                                          'callouts.',
                                                          'tags': ['two_cups', 'food', 'product_still']},
 'media/chagee/tiramisu-teas-1-1714832280077078-03.jpg': {'sha256': 'd62dd3a0d7a83e5c4386a8aa57b28d848fc784f9b945acee81fc02c7a673e5db',
                                                          'observations': 'CHAGEE single elaborately patterned '
                                                                          'cup in an overlapping photo layout.',
                                                          'tags': ['single_cup', 'food', 'product_still']},
 'media/chagee/tiramisu-teas-2-1891550318706123-01.jpg': {'sha256': '951577ec4a09c80896815c7ecc31426eec6dad24ec2edc789a2f4c88dbdb4578',
                                                          'observations': 'CHAGEE single plain tan drink and '
                                                                          'ingredient inset; same bytes as '
                                                                          'corresponding first-series image.',
                                                          'tags': ['single_cup', 'food', 'product_still']},
 'media/chagee/tiramisu-teas-2-1891550318706123-02.jpg': {'sha256': 'bc48b62056e162a1f0544210309bbb1f4ee10de0aa98268d96493ab2a8e10dac',
                                                          'observations': 'CHAGEE two green/tan cups and '
                                                                          'callouts; same bytes as '
                                                                          'corresponding first-series image.',
                                                          'tags': ['two_cups', 'food', 'product_still']},
 'media/chagee/tiramisu-teas-2-1891550318706123-03.jpg': {'sha256': 'd62dd3a0d7a83e5c4386a8aa57b28d848fc784f9b945acee81fc02c7a673e5db',
                                                          'observations': 'CHAGEE single patterned cup; same '
                                                                          'bytes as corresponding first-series '
                                                                          'image.',
                                                          'tags': ['single_cup', 'food', 'product_still']},
 'media/dailyobjects/stack-leatherette-fit-and-finish-2566306807184176-01.jpg': {'sha256': '84641d7970479c13e695d05abef4b0bb6d8c64a00998f6b15059df7952253009',
                                                                                 'observations': 'Diagonal fan '
                                                                                                 'of colored '
                                                                                                 'Stack '
                                                                                                 'Leatherette '
                                                                                                 'phone cases '
                                                                                                 'with camera '
                                                                                                 'cutouts.',
                                                                                 'tags': ['product_range',
                                                                                          'sequence']},
 'media/dailyobjects/stack-leatherette-fit-and-finish-2566306807184176-02.jpg': {'sha256': '0d227245fcc86225e28241b211894a9f5a5676819dad57b005e7756cc2893983',
                                                                                 'observations': 'Close-up of '
                                                                                                 'a blue phone '
                                                                                                 'case and its '
                                                                                                 'raised '
                                                                                                 'side/front '
                                                                                                 'edges.',
                                                                                 'tags': ['detail',
                                                                                          'sequence']},
 'media/dailyobjects/stack-leatherette-fit-and-finish-2566306807184176-03.jpg': {'sha256': '05e4be2f1dbec68878f5411224639ada6a65303067f853fdf3c183b93ec07953',
                                                                                 'observations': 'Seated '
                                                                                                 'person '
                                                                                                 'holding a '
                                                                                                 'red-cased '
                                                                                                 'phone.',
                                                                                 'tags': ['lifestyle',
                                                                                          'sequence']},
 'media/dailyobjects/stack-leatherette-fit-and-finish-2566306807184176-04.jpg': {'sha256': 'f5ee817aff5b5f85ed1ec9e50216cd99e9d1e5ef70a92f80224cd283325d1f22',
                                                                                 'observations': 'Beige case '
                                                                                                 'close-up '
                                                                                                 'around the '
                                                                                                 'raised '
                                                                                                 'camera '
                                                                                                 'rings, with '
                                                                                                 'protection '
                                                                                                 'heading.',
                                                                                 'tags': ['detail',
                                                                                          'camera',
                                                                                          'sequence']},
 'media/dailyobjects/stack-leatherette-fit-and-finish-2566306807184176-05.jpg': {'sha256': '9414d653e524076b956c1c3d8d7ae76eb603e9555f6ec33fefab3b640895a415',
                                                                                 'observations': 'Exploded '
                                                                                                 'diagram of '
                                                                                                 'red case '
                                                                                                 'side '
                                                                                                 'controls, '
                                                                                                 'headed '
                                                                                                 'Always In '
                                                                                                 'Control.',
                                                                                 'tags': ['diagram',
                                                                                          'controls',
                                                                                          'sequence']},
 'media/dailyobjects/stack-leatherette-fit-and-finish-2566306807184176-06.jpg': {'sha256': '884ef45ff76ae0fbcfbc14214a35d04346f57c4d3525d8c43cc3f8cf1177f47f',
                                                                                 'observations': 'Seated '
                                                                                                 'person holds '
                                                                                                 'a '
                                                                                                 'black-cased '
                                                                                                 'phone '
                                                                                                 'against '
                                                                                                 'their leg.',
                                                                                 'tags': ['lifestyle',
                                                                                          'sequence']},
 'media/dailyobjects/stack-leatherette-fit-and-finish-2566306807184176-07.jpg': {'sha256': '7999716b2a3f99e5164a14b123ecd51f92bcbd6ee43fb1a3d0a50b5bf7928cb3',
                                                                                 'observations': 'Multiple '
                                                                                                 'cases '
                                                                                                 'together '
                                                                                                 'with straps '
                                                                                                 'or '
                                                                                                 'accessories; '
                                                                                                 'Do More With '
                                                                                                 'Stack '
                                                                                                 'heading.',
                                                                                 'tags': ['product_range',
                                                                                          'accessories',
                                                                                          'sequence']},
 'media/dailyobjects/stack-leatherette-fit-and-finish-2566306807184176-08.jpg': {'sha256': 'ed3d55f6e5c9ea4656bbd0a4962a2d7398817a4ec9e5b9f5407b3eb97405ef52',
                                                                                 'observations': 'Three '
                                                                                                 'differently '
                                                                                                 'colored '
                                                                                                 'cased phones '
                                                                                                 'on a red '
                                                                                                 'circular '
                                                                                                 'table.',
                                                                                 'tags': ['product_range',
                                                                                          'sequence']},
 'media/draftkings/battle-royale-app-1697032385453118.jpg': {'sha256': 'e800580c8f71544240a20d229a49fc1e23c3746bc4bad96c4450549f72e0906f',
                                                             'observations': 'Black and orange Battle Royale '
                                                                             'title graphic.',
                                                             'tags': ['title_card', 'game']},
 'media/draftkings/football-season-app-1321092556798997.jpg': {'sha256': '93190b1a7435793a009ea549e5861dd38d7b35e0797f9ff82e76d9b57576cbd1',
                                                               'observations': 'Dark football-season graphic '
                                                                               'with $50,000 text and a '
                                                                               'standings-like screen inset.',
                                                               'tags': ['game', 'screenshot', 'price_text']},
 'media/dunkin/app-linked-breakfast-bundle-preview-3066598337020872.jpg': {'sha256': '83c6a6d2a9d4afcc1fc16e1727ed7c1b2d18167623720097c9c91e581af98d2f',
                                                                           'observations': 'Person holds a '
                                                                                           'sandwich and iced '
                                                                                           'drink; overlaid '
                                                                                           "Dunkin' meal-deal "
                                                                                           'copy.',
                                                                           'tags': ['product_in_hand',
                                                                                    'food',
                                                                                    'offer']},
 'media/flipkart/apparel-first-order-2747340085716616.jpg': {'sha256': 'cc7fbf414be9686ee6f6a51276213423eaaecf140a49e4e2444ab51e493e1b46',
                                                             'observations': 'Model in a black collared shirt '
                                                                             'against white.',
                                                             'tags': ['apparel', 'product_still']},
 'media/flipkart/pet-accessory-first-order-4829636330599991.jpg': {'sha256': '5323eb9286a0ab649c8d3d11720c318541ad16b6c48bbf77cf75e57dad464807',
                                                                   'observations': 'Red circular textured '
                                                                                   'object on white; exact '
                                                                                   'product use not '
                                                                                   'discernible from the image '
                                                                                   'alone.',
                                                                   'tags': ['product_still']},
 'media/ford-pro-uk/e-transit-custom-grant-1446723580690528.jpg': {'sha256': '80d3f98ee75ce4d4fa4b71cf8deee248966c7fd0279ff36cbbb6a1424ac9dcde',
                                                                   'observations': 'Rear van doors open by a '
                                                                                   'worker, with Clock In, '
                                                                                   'Fully Charged and '
                                                                                   'E-Transit text.',
                                                                   'tags': ['vehicle', 'in_use', 'headline']},
 'media/ford-pro-uk/ranger-72-hour-test-drive-1346224535237521.jpg': {'sha256': 'a2c0f2e9db3a343a229702acd63eec41c26b1064ea705d48218886d8cbf7944f',
                                                                      'observations': 'Orange pickup with a '
                                                                                      'prominent invitation to '
                                                                                      'book a 72-hour test '
                                                                                      'drive.',
                                                                      'tags': ['vehicle', 'action_text']},
 'media/gong-cha-vietnam/mint-series-drinks-preview-1803877917548951.jpg': {'sha256': 'c2fac568b18be67d284b1f300305940ec01b44f6c8aca29526007bf164430411',
                                                                            'observations': 'Mint-themed '
                                                                                            'beverages and '
                                                                                            'toppings styled '
                                                                                            'on a light blue '
                                                                                            'background.',
                                                                            'tags': ['food', 'product_range']},
 'media/google-pixel/hilight-messaging-feature-preview-1961730711459941.jpg': {'sha256': 'f31d59750c2a81ecd72adf8eeb96e7d20540c0842b98a027084a6bec569dcfc7',
                                                                               'observations': 'Watch face '
                                                                                               'close-up with '
                                                                                               'glowing '
                                                                                               'graphic and '
                                                                                               'green message '
                                                                                               'styling.',
                                                                               'tags': ['wearable', 'screen']},
 'media/ikea/free-kit-family-context-1336231831609815.jpg': {'sha256': '18910fcb79c79eca313bab5e580bede1938df2591dd472538624b541a3bcfc86',
                                                             'observations': 'Woman holding a drill in front '
                                                                             'of a dresser with a child '
                                                                             'behind; Anchoring furniture '
                                                                             'keeps homes safer heading.',
                                                             'tags': ['safety', 'person', 'headline']},
 'media/ikea/wall-anchoring-dresser-1642332730796213.jpg': {'sha256': 'a925d723be15e7bac58cd50eb04752cc723566b143d35be4b5ef65165f2a620d',
                                                            'observations': 'Adult next to a tilted white '
                                                                            'dresser with household objects '
                                                                            'and a safety headline.',
                                                            'tags': ['safety',
                                                                     'product_demonstration',
                                                                     'headline']},
 'media/ikea/wall-anchoring-family-safety-1471885648118788-preview-1642332730796213.jpg': {'sha256': 'a925d723be15e7bac58cd50eb04752cc723566b143d35be4b5ef65165f2a620d',
                                                                                           'observations': 'Same '
                                                                                                           'bytes '
                                                                                                           'as '
                                                                                                           'the '
                                                                                                           'dresser '
                                                                                                           'still; '
                                                                                                           'adult '
                                                                                                           'beside '
                                                                                                           'tilted '
                                                                                                           'dresser '
                                                                                                           'and '
                                                                                                           'the '
                                                                                                           'safety '
                                                                                                           'headline.',
                                                                                           'tags': ['safety',
                                                                                                    'product_demonstration',
                                                                                                    'headline']},
 'media/ikea/wall-anchoring-general-959169843241535-preview-1881889356124209.jpg': {'sha256': '555558fb98409d134305b82e0a97e9c6b32d1a08da4d2c454493972ef3d4e929',
                                                                                    'observations': 'Similar '
                                                                                                    'tilted-dresser '
                                                                                                    'scene '
                                                                                                    'with the '
                                                                                                    'upper '
                                                                                                    'area '
                                                                                                    'blank in '
                                                                                                    'the '
                                                                                                    'supplied '
                                                                                                    'still.',
                                                                                    'tags': ['safety',
                                                                                             'product_demonstration']},
 'media/lindt/christmas-gifts-delivered-1155160400293009.jpg': {'sha256': 'a7f489037b04d0d37a31522f3389085f535b1490e7f547ff6242e343a4e43279',
                                                                'observations': 'Red holiday gift packages '
                                                                                'with Lindt delivery headline.',
                                                                'tags': ['gift', 'holiday', 'headline']},
 'media/linkedin/designed-to-work-1117316390974202.jpg': {'sha256': 'a2487de8a1e335f3be547e45f1481804f8bc7f77a7b70be5c4aa6a3ab4f9a376',
                                                          'observations': 'Person reclines on a large seat '
                                                                          'with LinkedIn spending headline.',
                                                          'tags': ['person', 'headline']},
 'media/linkedin/views-without-conversions-1132163459198338.jpg': {'sha256': '92e01a8abb7320e4d6b83290a9a3ab34dc833a8659e0e5aa9bd7739dde492268',
                                                                   'observations': 'Person at a table with '
                                                                                   'LinkedIn spending '
                                                                                   'headline.',
                                                                   'tags': ['person', 'headline']},
 'media/meesho/first-order-offer-953573607005202.jpg': {'sha256': '2145ea5529d66cbf3c6d379bce3a999bf2058770bc6fcc5f65af4a89907e27b4',
                                                        'observations': 'Red, cream and gold outfit on white.',
                                                        'tags': ['apparel', 'product_still']},
 'media/meesho/returning-shopper-offer-1452758810354364.jpg': {'sha256': 'f21501e9763fb79e3b19fd88fe0ca703b52cf007172433f9d3d14953a656a36c',
                                                               'observations': 'Cluster of gold and purple '
                                                                               'balloons.',
                                                               'tags': ['product_still']},
 'media/new-balance/holiday-footwear-in-store-29554070647538336.jpg': {'sha256': '713748e3c48917125058f67d6c095d058d8f9be80f7a2190f2f5b30c7dacbbc5',
                                                                       'observations': 'Gift bags and boxes '
                                                                                       'with up to 40% off '
                                                                                       'select styles '
                                                                                       'headline.',
                                                                       'tags': ['discount', 'holiday']},
 'media/nike/air-monarch-on-and-off-field-1362780035846833.jpg': {'sha256': 'c1a24b1e5c84ac351dd72523cd33c556bc1c53755c5777cd244c6b90b0cf2643',
                                                                  'observations': 'White Nike shoe with dark '
                                                                                  'swoosh on white.',
                                                                  'tags': ['footwear',
                                                                           'light_colorway',
                                                                           'product_still']},
 'media/nike/air-monarch-work-3422506447952881.jpg': {'sha256': '5b6f431ec2dc8feee49f76090b09d0d652b156dadb906102678a76a5aebbaf4b',
                                                      'observations': 'Black Nike shoe shown in profile on '
                                                                      'white.',
                                                      'tags': ['footwear', 'dark_colorway', 'product_still']},
 'media/nvidia/ai-factory-build-1713723466935127.jpg': {'sha256': '4dca61a27eee7e046b4b507105a08c7e6799be52fab2d8199526250cea228891',
                                                        'observations': 'Person reaches toward a server rack '
                                                                        'panel.',
                                                        'tags': ['person', 'infrastructure']},
 'media/nvidia/ai-factory-roi-1124811817134233.jpg': {'sha256': '6caf158879b1636c06a7a09665b487bc46880665ec43348208c4edf8c6ed411b',
                                                      'observations': 'Aisle of server racks without a '
                                                                      'foreground person.',
                                                      'tags': ['infrastructure']},
 'media/postman/api-platform-finserv-guide-4126846444292440.jpg': {'sha256': '6ebe1c340744153d76f7b3c8d9a82fbbe4f24ec6645b6c19e44430104c2c7a24',
                                                                   'observations': 'API sprawl headline and '
                                                                                   'Read the guide graphic; '
                                                                                   'cover names Platform '
                                                                                   'Engineering for Financial '
                                                                                   'Services.',
                                                                   'tags': ['document_cover',
                                                                            'headline',
                                                                            'action_text']},
 'media/postman/api-platform-guide-908447204974668.jpg': {'sha256': '662b7620fa7162aa9448c4ef9bd165ee6b99edd7f7bae5715f85ce963925a6dc',
                                                          'observations': 'Same main API-sprawl headline; '
                                                                          'cover reads API Platform '
                                                                          'Engineering, without Financial '
                                                                          'Services subtitle.',
                                                          'tags': ['document_cover',
                                                                   'headline',
                                                                   'action_text']},
 'media/puma/app-early-access-1829335934289583.jpg': {'sha256': 'c926cfa439764c5913253a374d8002cf8c819f0d08738139107c6aabb9858c55',
                                                      'observations': 'Two people in red and black outfits in '
                                                                      'a furnished room; Puma mark.',
                                                      'tags': ['apparel', 'lifestyle']},
 'media/puma/app-exclusive-drops-1080446293931056.jpg': {'sha256': 'b277ccf313c8c81b782781f03ace008b55ac56a9fc0bdd637f546ffddf7272ef',
                                                         'observations': 'Person holding a phone in a '
                                                                         'magenta-lit setting; Puma mark.',
                                                         'tags': ['lifestyle', 'device']},
 'media/ramp/ai-cost-ownership-2699190287187759.jpg': {'sha256': 'f8e86ffa7faf2ddccf268ec497521a7b6d40e9245ce1b2f4d88befaac126c79d',
                                                       'observations': 'Ramp cost-ownership headline with a '
                                                                       'sample spending dashboard card.',
                                                       'tags': ['headline', 'screenshot']},
 'media/ramp/ai-spend-visibility-29895819873336825.jpg': {'sha256': 'a4d3551494c54f0db28d09441429f55cd8dd47d4da786a878d9c89125c7fbd53',
                                                          'observations': 'Ramp spend-change headline with a '
                                                                          'token-spend dashboard card.',
                                                          'tags': ['headline', 'screenshot']},
 'media/renault/discover-kangoo-28046608111677272.jpg': {'sha256': 'fe24acda3831e505153c723d89e9e56fa6adddc9e090254ba65a2d2d8404466b',
                                                         'observations': 'White van on a gray presentation '
                                                                         'background with Renault Kangoo Van '
                                                                         'text.',
                                                         'tags': ['vehicle', 'product_still']},
 'media/renault/kangoo-electric-test-drive-958576530566999.jpg': {'sha256': '5f5dc21e8c6925dad8cd04a84ce4e2d41fc129476507396210f61b27bc8a14ae',
                                                                  'observations': 'White van by a building '
                                                                                  'with Renault Kangoo E-Tech '
                                                                                  'Electric text.',
                                                                  'tags': ['vehicle',
                                                                           'product_still',
                                                                           'model_label']},
 'media/square/merchant-payment-setup-1430259711995845.jpg': {'sha256': '5ce51d7044dae70954f7043921ce3a854ea48aa4053c3a5a9d62b6a400413bdc',
                                                              'observations': 'Square setup/sell headline '
                                                                              'above a merchant counter scene.',
                                                              'tags': ['merchant', 'headline']},
 'media/square/stored-card-invoice-workflow-1035355455972728.jpg': {'sha256': '0c838cfe50bb1b91dac4d6ae4e04742eea47e40449b3be613cec1e03a90a22b6',
                                                                    'observations': 'Square get-paid-faster '
                                                                                    'headline above a '
                                                                                    'service-counter scene.',
                                                                    'tags': ['merchant', 'headline']},
 'media/target/airpods-max-product-still-1136690552479592.jpg': {'sha256': '878f16afcef82c3dd2fd85f6b7746b0a410f691d714c8952da2b36ae4c7458c2',
                                                                 'observations': 'White separate in-ear '
                                                                                 'earbuds pictured on white. '
                                                                                 'The filename alone does not '
                                                                                 'establish AirPods Max '
                                                                                 'headphones.',
                                                                 'tags': ['earbuds', 'product_still']},
 'media/target/airpods-max-sound-waves-3648227128660176.jpg': {'sha256': 'a2df500572ea8c0ce9c336acfbc6d9ef93f4d2ad3a80897f7fb1cb822d1217c3',
                                                               'observations': 'Over-ear headphones with '
                                                                               'concentric colored bands and '
                                                                               'AirPods Max 2 text.',
                                                               'tags': ['headphones',
                                                                        'product_still',
                                                                        'model_label']},
 'media/target/apple-holiday-assortment-1332346628909092.jpg': {'sha256': '9cbb12cb2f6e639f51b6b21e70e61bf560bd34804bf26165ff4c13316f29eca5',
                                                                'observations': 'Holiday collage of phone and '
                                                                                'other Apple products with '
                                                                                'Give the gift of whoa '
                                                                                'heading.',
                                                                'tags': ['product_range',
                                                                         'holiday',
                                                                         'headline']},
 'media/target/apple-watch-series-12-1413050974101019.jpg': {'sha256': 'ed212e2f50c41f0e578bb2216f518f11baaf5faa44a54157422d616297410221',
                                                             'observations': 'Watch hero with New label and '
                                                                             'heart-rate sensing headline.',
                                                             'tags': ['wearable', 'product_still', 'headline']}}

VIDEO_OBSERVATIONS = {'media/amazon/grocery-feeding-a-household-1075967455322605.mp4': {'sha256': 'c021e5978c8fe6187f158eaabfed8836b9d3366dcaeb6012b95a94f7592bf8ce',
                                                                   'samples_ms': [[601,
                                                                                   'Woman at a doorstep with '
                                                                                   'grocery boxes'],
                                                                                  [4805,
                                                                                   'Hand holds a phone with a '
                                                                                   'grocery/low-prices screen'],
                                                                                  [9309,
                                                                                   'People at a shared table '
                                                                                   'with food'],
                                                                                  [13213,
                                                                                   'Grocery bag and Spend less '
                                                                                   '/ Smile more end-card']]},
 'media/amazon/grocery-fiber-staples-1651592216504856.mp4': {'sha256': '8f8286d80b648766fcab7d8ff07627f511356f1cd05ffc18fbbdb550243bf95d',
                                                             'samples_ms': [[601,
                                                                             'Woman at a doorstep with grocery '
                                                                             'boxes'],
                                                                            [4805,
                                                                             'Woman at a table with a mug'],
                                                                            [9309,
                                                                             'Man drinking from a mug in '
                                                                             'kitchen'],
                                                                            [13213,
                                                                             'Grocery bag and Spend less / '
                                                                             'Smile more end-card']]},
 'media/att/bring-your-phone-video-1001434886017838.mp4': {'sha256': 'ec49adf55a0bb8fd3909f1a644a63b9ef5e7ff88ba9f06535c49ca80f28147a0',
                                                           'samples_ms': [[480, 'AT&T globe on cyan'],
                                                                          [3840, 'Same phones. New plan.'],
                                                                          [7440,
                                                                           'AT&T Unlimited pricing text '
                                                                           'begins'],
                                                                          [10560,
                                                                           '$25 pricing and hands displaying '
                                                                           'phones']]},
 'media/barnes-and-noble/calico-critters-country-home-1589523562945412.mp4': {'sha256': '24dcb1dc7c3a13ee9bc232efc0e5181a6590c9436124182ac2cc628a6a5a3317',
                                                                              'samples_ms': [[1200,
                                                                                              'Calico Critters '
                                                                                              'holiday border '
                                                                                              'and miniature '
                                                                                              'house'],
                                                                                             [9600,
                                                                                              'Rabbit toy and '
                                                                                              'miniature '
                                                                                              'interior'],
                                                                                             [18600,
                                                                                              'Many rabbit '
                                                                                              'figures and '
                                                                                              'playsets'],
                                                                                             [26400,
                                                                                              'Child holds a '
                                                                                              'toy figure']]},
 'media/barnes-and-noble/calico-critters-cozy-cottage-1540755104503237.mp4': {'sha256': 'ec83bda8a98502fabaaee871c05d1130a55c3dd1cadb47668f8a8b4f521ff1b3',
                                                                              'samples_ms': [[601,
                                                                                              'Calico Critters '
                                                                                              'house and '
                                                                                              'figures'],
                                                                                             [4805,
                                                                                              'Child beside '
                                                                                              'red-roof house'],
                                                                                             [9309,
                                                                                              'Split view of '
                                                                                              'miniature '
                                                                                              'bedroom and '
                                                                                              'bath'],
                                                                                             [13213,
                                                                                              'Packaging and '
                                                                                              'open house '
                                                                                              'display']]},
 'media/bose/coastal-quietcomfort-headphones-4530401040552792.mp4': {'sha256': '8cb7d7203b3bbdac35a47a4a9ddc0f239b4279b04f3c8df212de08aea75f4108',
                                                                     'samples_ms': [[523,
                                                                                     'Pale-blue '
                                                                                     'headphones/earbuds and '
                                                                                     'Coastal label'],
                                                                                    [4181,
                                                                                     'Person in denim with '
                                                                                     'Soak up epic sound'],
                                                                                    [8101,
                                                                                     'Headphones hanging '
                                                                                     'against denim'],
                                                                                    [11499,
                                                                                     'Person wearing pale-blue '
                                                                                     'headphones']]},
 'media/cadbury/secret-santa-jeff-15s-1869056634436699.mp4': {'sha256': '12af1ba85ebe371b4356165a317805f5e7af113a23e1a01d10037cc26efc2a16',
                                                              'samples_ms': [[600,
                                                                              'Purple Secret Santa booth sign'],
                                                                             [4800,
                                                                              'Live person at seasonal booth '
                                                                              'with a gift prompt placard'],
                                                                             [9300,
                                                                              'Person holds a different '
                                                                              'placard'],
                                                                             [13200,
                                                                              'Purple booth branding fills '
                                                                              'more of the scene']]},
 'media/cadbury/secret-santa-jeff-6s-1654608049659933.mp4': {'sha256': 'e47e8774b9d1cbdabbbac1aae158265b39e4bcfcf1b9834c13ca4d5617160b8f',
                                                             'samples_ms': [[242, 'Purple Secret Santa booth'],
                                                                            [1933,
                                                                             'Live person at booth with purple '
                                                                             'message placard'],
                                                                            [3745, 'Live person at booth'],
                                                                            [5315,
                                                                             'Close purple Secret Santa '
                                                                             'sign']]},
 'media/cadbury/secret-santa-shushing-santa-10s-4489686971290814.mp4': {'sha256': '0f208dc3891e03ea92f3716ff3e1435044383fc7f8a93c04929cf004a8ba8824',
                                                                        'samples_ms': [[400,
                                                                                        'Purple text card with '
                                                                                        'free-gift promise and '
                                                                                        'lower Secret Santa '
                                                                                        'branding'],
                                                                                       [3200,
                                                                                        'Illustrated Santa '
                                                                                        'enters beneath text'],
                                                                                       [6200,
                                                                                        'Illustrated Santa '
                                                                                        'with finger to lips'],
                                                                                       [8800,
                                                                                        'Same gift promise and '
                                                                                        'shushing Santa '
                                                                                        'illustration']]},
 'media/cursor/demo-first-review-1533986461599660.mp4': {'sha256': '10992cfb1827925cf34289d6e01a79e6822657451ac396ec366e75e441a21367',
                                                         'samples_ms': [[1054,
                                                                         'Dark-haired person behind laptop'],
                                                                        [8435,
                                                                         'Close view of same person in room'],
                                                                        [16343,
                                                                         'Person angled beside a dark board'],
                                                                        [23197,
                                                                         'Close view mid-conversation']]},
 'media/cursor/review-agent-work-faster-1594766782215046.mp4': {'sha256': 'a450e4b6986e41abbc189f42bc1f6349a63299963027c97182cbab11582fe971',
                                                                'samples_ms': [[1114,
                                                                                'Green-sweater person at '
                                                                                'table, no laptop in view'],
                                                                               [8916,
                                                                                'Dark-haired person behind '
                                                                                'laptop'],
                                                                               [17274, 'Tight face close-up'],
                                                                               [24518,
                                                                                'Person behind laptop turns '
                                                                                'sideways']]},
 'media/dailyobjects/stack-leatherette-camera-control-1737526587462512.mp4': {'sha256': '0bb5980ebb8ecd6ab90d6a18b0fa9778d97421cef638836192f6cf65fda084e6',
                                                                              'samples_ms': [[1985,
                                                                                              'Red case '
                                                                                              'edge/profile'],
                                                                                             [15883,
                                                                                              'Black and red '
                                                                                              'case parts with '
                                                                                              'logos'],
                                                                                             [30773,
                                                                                              'Red case side '
                                                                                              'control '
                                                                                              'close-up'],
                                                                                             [43677,
                                                                                              'Colored cases '
                                                                                              'with open '
                                                                                              'camera '
                                                                                              'cutouts']]},
 'media/github/automate-release-notes-1123269653856922.mp4': {'sha256': '5e0c05a82654b7e849ee608daa722e14d84a08e5d118cfaf3e4f3580008ce6d0',
                                                              'samples_ms': [[479,
                                                                              'GitHub Copilot app branding and '
                                                                              'interface'],
                                                                             [3829,
                                                                              'Configuration dialog over app '
                                                                              'interface'],
                                                                             [7419,
                                                                              'App page with configuration '
                                                                              'dialog gone'],
                                                                             [10531,
                                                                              'Text-heavy generated-looking '
                                                                              'page']]},
 'media/github/one-patch-every-repo-1029248403561261.mp4': {'sha256': '675195c2cee0da7203f326f271a0c349f4ca1180d344e294f5f83c8ba9a2c58b',
                                                            'samples_ms': [[600,
                                                                            'GitHub Copilot interface and A '
                                                                            'single change headline'],
                                                                           [4800, 'Workflow-style UI screen'],
                                                                           [9300, 'Review-like page with text'],
                                                                           [13200,
                                                                            'Code change/diff-style view']]},
 'media/hersheys/creme-bars-15s-1419606686685883.mp4': {'sha256': '116610e31f2f5d22c3b6e6781e068460926638439a6e620c106fab9414bb4299',
                                                        'samples_ms': [[601,
                                                                        'Person in yellow holds packaged bar '
                                                                        'on train'],
                                                                       [4805,
                                                                        'Dark-haired person in train setting'],
                                                                       [9309, 'Transit platform scene'],
                                                                       [13213,
                                                                        'Two packaged bars and Creme Bars '
                                                                        'branding']]},
 'media/hersheys/creme-bars-6s-1071196952278470.mp4': {'sha256': 'c73eeb90b9393caca7372697777019d19b84211e37c38349ddc7308bb369f92f',
                                                       'samples_ms': [[242,
                                                                       'Packaged orange-accented bar held in '
                                                                       'foreground'],
                                                                      [1935,
                                                                       'Purple-accented packaged bar in '
                                                                       'foreground'],
                                                                      [3750, 'People inside a train'],
                                                                      [5322,
                                                                       'Creme Bars end branding over people']]},
 'media/jbl/soundgear-sisters-getaway-1148597707925628.mp4': {'sha256': '4b736c58689f025cc7bbd5288845167dfdccc734f601bd87d1fef7f49fd187a6',
                                                              'samples_ms': [[1723, 'Two people hug indoors'],
                                                                             [13781,
                                                                              'Green-lit recreation scene'],
                                                                             [26701, 'Two people pose indoors'],
                                                                             [37899,
                                                                              'Outdoor gathering with person '
                                                                              'raising arm']]},
 'media/jbl/soundgear-sisters-training-1022795287549995.mp4': {'sha256': '091501a2a5173d7235facd65a23b7415700d96cecfc9ac07d485c5f61906bca5',
                                                               'samples_ms': [[2157,
                                                                               'Runner in pink outdoors with '
                                                                               'subtitles'],
                                                                              [17259,
                                                                               'Two people stand indoors'],
                                                                              [33438,
                                                                               'Side profile and visible blue '
                                                                               'ear clip outdoors'],
                                                                              [47461,
                                                                               'Two people outdoors by wooden '
                                                                               'structure']]},
 'media/lovable/tools-that-fit-15s-2671352843267916.mp4': {'sha256': 'a92f1ba9e1a3db4ebc15e0053fc2cae7af5c3bc5e84a3b3cedd7a7efaa7ef669',
                                                           'samples_ms': [[600, 'Group chat about shift cover'],
                                                                          [4800,
                                                                           'Typed shared-schedule prompt'],
                                                                          [9300, 'Weekly schedule grid in app'],
                                                                          [13200,
                                                                           'Build what you need with logo']]},
 'media/lovable/tools-that-fit-35s-1553684446562893.mp4': {'sha256': '4d4ffa953653f0c338b81774ad1360b25f5186e9999007dd8874d0af227369c2',
                                                           'samples_ms': [[1385,
                                                                           'Person addresses camera with '
                                                                           'caption overlay'],
                                                                          [11083,
                                                                           'Laptop display with caption '
                                                                           'overlay'],
                                                                          [21472,
                                                                           'Person holds red object while '
                                                                           'speaking on camera'],
                                                                          [30477,
                                                                           'Return to person speaking, with '
                                                                           'caption']]},
 'media/red-bull/festive-plans-1-1141689365129194.mp4': {'sha256': '46610e58607f57a96862153b7f4da939d22b9127288c64ecdc7800546e414e4d',
                                                         'samples_ms': [[240,
                                                                         'Animated holiday figures around a '
                                                                         'table'],
                                                                        [1920, 'Close stylized table scene'],
                                                                        [3720,
                                                                         'Illustrated character raises glass'],
                                                                        [5280,
                                                                         'Two cans in decorative sleigh '
                                                                         'arrangement']]},
 'media/red-bull/festive-plans-2-4732549503647523.mp4': {'sha256': '839b3cad17a961f1a5c10ff2384af13cab0d05c8695c50530e16f360e20b1690',
                                                         'samples_ms': [[240,
                                                                         'Animated holiday figures around a '
                                                                         'table'],
                                                                        [1920, 'Close stylized table scene'],
                                                                        [3720,
                                                                         'Illustrated character raises glass'],
                                                                        [5280,
                                                                         'Two cans in decorative sleigh '
                                                                         'arrangement']]},
 'media/samsung/fold8-keep-group-chats-1127073049896464.mp4': {'sha256': '7b7320fd2f14dcc723438f5b8254759cc2cc4be4d7c6f519fd823e148af2f990',
                                                               'samples_ms': [[601,
                                                                               'Samsung presents over seated '
                                                                               'woman'],
                                                                              [4805,
                                                                               'Woman in conversational room '
                                                                               'setting'],
                                                                              [9309, 'Seated man gesturing'],
                                                                              [13213,
                                                                               'Fold phone render and RCS '
                                                                               'Messaging text']]},
 'media/samsung/fold8-quick-share-2640137879781161.mp4': {'sha256': '54c9fbf06c627531fa7a4b52a754c8ad416efc8b4ed2190eb8fdc20a3f2db9da',
                                                          'samples_ms': [[601,
                                                                          'Samsung presents over seated woman'],
                                                                         [4805, 'Two people on couch'],
                                                                         [9309,
                                                                          'Fold screen with Quick Share label'],
                                                                         [13213,
                                                                          'Fold phone render and Quick Share '
                                                                          'text']]},
 'media/starbucks/payment-and-rewards-1154833236943632.mp4': {'sha256': '869e6a69e8571ad6eb748102ef91bf9dced9531971b6b808edfc743379d7406a',
                                                              'samples_ms': [[400,
                                                                              'Order in the app beside phone '
                                                                              'UI'],
                                                                             [3200, 'Seasonal drinks'],
                                                                             [6200,
                                                                              'Text about paying with cash, '
                                                                              'card or app'],
                                                                             [8800,
                                                                              'Drinks and rewards message']]},
 'media/starbucks/scheduled-pickup-1094349916323568.mp4': {'sha256': '08d02f11cb52ac9dce6da9fce9ba23812b932fb6633b96cbd634d91009188d23',
                                                           'samples_ms': [[400,
                                                                           'Coffee break over person holding '
                                                                           'drink'],
                                                                          [3200,
                                                                           'Phone-in-hand shot with Order '
                                                                           'ahead in the app'],
                                                                          [6200,
                                                                           'Pickup-time selector and '
                                                                           'time-choice text'],
                                                                          [8800,
                                                                           'Download the app and join end '
                                                                           'prompt']]},
 'media/stripe/get-paid-without-code-956203527035969.mp4': {'sha256': '4d89c7306b0ab1fcb8847b9d7f18fb6b16f530e39adfe587e215def6095a5378',
                                                            'samples_ms': [[1036,
                                                                            'Purple title card about building '
                                                                            'faster'],
                                                                           [8288,
                                                                            'UI menu showing Invoice and '
                                                                            'Subscription'],
                                                                           [16058,
                                                                            'Pale interface and small bubble'],
                                                                           [22792,
                                                                            'Purple end card about selling '
                                                                            'with payment links']]},
 'media/stripe/share-a-payment-link-1683921193299585.mp4': {'sha256': '9ca1992e45a042047f27da99b46e4973bcd38536222882194b446ad2dce296df',
                                                            'samples_ms': [[1852,
                                                                            'Presenter wearing cap and '
                                                                            'glasses, overlaid captions'],
                                                                           [14815,
                                                                            'Presenter with browser/app '
                                                                            'interface above'],
                                                                           [28704,
                                                                            'Presenter with dashboard and PAID '
                                                                            'overlay'],
                                                                           [40741,
                                                                            'Presenter with caption overlay']]}}

WINDOW_OBSERVATIONS = {('media/amazon/grocery-feeding-a-household-1075967455322605.mp4', 4900, 10500): {'samples_ms': [5572,
                                                                                                 7812,
                                                                                                 9828],
                                                                                  'observation': 'Shared '
                                                                                                 'food-laden '
                                                                                                 'table with '
                                                                                                 'several '
                                                                                                 'diners in '
                                                                                                 'all three '
                                                                                                 'sampled '
                                                                                                 'frames'},
 ('media/amazon/grocery-fiber-staples-1651592216504856.mp4', 4900, 10500): {'samples_ms': [5572, 7812, 9828],
                                                                            'observation': 'Woman with mug and '
                                                                                           'man drinking in '
                                                                                           'separate shots; '
                                                                                           'the shared '
                                                                                           'meal-table '
                                                                                           'composition from '
                                                                                           'the other cut is '
                                                                                           'not visible in '
                                                                                           'these samples'},
 ('media/att/bring-your-phone-video-1001434886017838.mp4', 1700, 5400): {'samples_ms': [2144, 3624, 4956],
                                                                         'observation': 'Same phones / New '
                                                                                        'plan text and, later, '
                                                                                        'hands holding phones; '
                                                                                        'no price at these '
                                                                                        'samples'},
 ('media/att/bring-your-phone-video-1001434886017838.mp4', 7200, 11600): {'samples_ms': [7728, 9488, 11072],
                                                                          'observation': 'At each sampled '
                                                                                         'point the AT&T card '
                                                                                         'shows a $25 figure '
                                                                                         'and phones in hands'},
 ('media/cursor/demo-first-review-1533986461599660.mp4', 0, 3000): {'samples_ms': [360, 1560, 2640],
                                                                    'observation': 'Dark-haired presenter '
                                                                                   'seated behind a visible '
                                                                                   'laptop in all samples'},
 ('media/cursor/review-agent-work-faster-1594766782215046.mp4', 0, 2900): {'samples_ms': [348, 1508, 2552],
                                                                           'observation': 'Green-sweater '
                                                                                          'interview angle, '
                                                                                          'with no laptop '
                                                                                          'visible in these '
                                                                                          'frames'},
 ('media/github/automate-release-notes-1123269653856922.mp4', 2700, 6200): {'samples_ms': [3120, 4520, 5780],
                                                                            'observation': 'Automation '
                                                                                           'configuration '
                                                                                           'modal with form '
                                                                                           'fields over the '
                                                                                           'Copilot App screen '
                                                                                           'in all samples'},
 ('media/github/automate-release-notes-1123269653856922.mp4', 8700, 11600): {'samples_ms': [9048, 10208, 11252],
                                                                             'observation': 'Text-heavy '
                                                                                            'generated result '
                                                                                            'screen, with no '
                                                                                            'setup modal in '
                                                                                            'these samples'},
 ('media/hersheys/creme-bars-15s-1419606686685883.mp4', 0, 3100): {'samples_ms': [372, 1612, 2728],
                                                                   'observation': 'Yellow-shirted commuter '
                                                                                  'holding/unwrapping bar; '
                                                                                  'face and train visible'},
 ('media/hersheys/creme-bars-6s-1071196952278470.mp4', 0, 3100): {'samples_ms': [372, 1612, 2728],
                                                                  'observation': 'Packaged bars in foreground '
                                                                                 'in early samples, then a '
                                                                                 'transit scene with people'},
 ('media/jbl/soundgear-sisters-training-1022795287549995.mp4', 400, 4400): {'samples_ms': [880, 2480, 3920],
                                                                            'observation': 'Waist-up running '
                                                                                           'shot with outdoor '
                                                                                           'setting and '
                                                                                           'captions; no '
                                                                                           'sustained close '
                                                                                           'framing of ear'},
 ('media/jbl/soundgear-sisters-training-1022795287549995.mp4', 31700, 35800): {'samples_ms': [32192,
                                                                                              33832,
                                                                                              35308],
                                                                               'observation': 'Street scene '
                                                                                              'followed by a '
                                                                                              'side-profile '
                                                                                              'shot with a '
                                                                                              'visible ear '
                                                                                              'clip, then '
                                                                                              'low-angle '
                                                                                              'person shot'},
 ('media/lovable/tools-that-fit-15s-2671352843267916.mp4', 0, 5200): {'samples_ms': [624, 2704, 4576],
                                                                      'observation': 'Shift group-chat '
                                                                                     'complaints, then the '
                                                                                     'typed request for a '
                                                                                     'shared schedule'},
 ('media/lovable/tools-that-fit-15s-2671352843267916.mp4', 6300, 11500): {'samples_ms': [6924, 9004, 10876],
                                                                          'observation': 'Weekly schedule '
                                                                                         'grid; later text '
                                                                                         'says one schedule '
                                                                                         'the whole team can '
                                                                                         'see'},
 ('media/samsung/fold8-quick-share-2640137879781161.mp4', 0, 5200): {'samples_ms': [624, 2704, 4576],
                                                                     'observation': 'People talking on couch '
                                                                                    'before the phone '
                                                                                    'demonstration'},
 ('media/samsung/fold8-quick-share-2640137879781161.mp4', 7800, 12000): {'samples_ms': [8304, 9984, 11496],
                                                                         'observation': 'Close foldable-phone '
                                                                                        'shot, Quick Share '
                                                                                        'interface, then '
                                                                                        'return to couch '
                                                                                        'scene'},
 ('media/starbucks/scheduled-pickup-1094349916323568.mp4', 0, 3900): {'samples_ms': [468, 2028, 3432],
                                                                      'observation': 'Drink opening changes to '
                                                                                     'phone-in-hand; Order '
                                                                                     'ahead in the app visible '
                                                                                     'at the 3.432s sample'},
 ('media/starbucks/scheduled-pickup-1094349916323568.mp4', 0, 10005): {'samples_ms': [1201, 5203, 8804],
                                                                       'observation': 'Coffee-break opening, '
                                                                                      'then pickup-time '
                                                                                      'selection, then '
                                                                                      'Download the app and '
                                                                                      'join'},
 ('media/stripe/get-paid-without-code-956203527035969.mp4', 20700, 24500): {'samples_ms': [21156, 22676, 24044],
                                                                            'observation': 'Purple '
                                                                                           'payment-links end '
                                                                                           'card in all three '
                                                                                           'samples'},
 ('media/stripe/share-a-payment-link-1683921193299585.mp4', 21000, 25800): {'samples_ms': [21576, 23496, 25224],
                                                                            'observation': 'Checkout example '
                                                                                           'with '
                                                                                           'payment-method '
                                                                                           'list including '
                                                                                           'wallet/card '
                                                                                           'indicators'}}

if __name__ == "__main__":
    main()
