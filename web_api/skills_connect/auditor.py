"""Deterministic lexical estimates and static trigger comparisons, never provider billing."""
from collections import Counter, defaultdict
from itertools import combinations
import re
import unicodedata

HARD = re.compile(r"\b(must|never|shall|required|gate|invariant|forbid(?:den)?|do not|only if|sha-?256|"
                  r"idempotent|receipt|acceptance criteria|transaction|rollback)\b|必须|严禁|禁止|门禁|不可逆|仅当|回执|验收条件|校验", re.I)
SCAFFOLD = re.compile(r"first understand|understand the|make a plan|analy[sz]e the|execute the plan|"
                      r"verify the result|summarize the|best practices|step by step|ensure quality|"
                      r"check the work|read the instructions|always be helpful|理解任务|理解需求|制定计划|"
                      r"执行计划|分析任务|检查结果|验证结果|总结结果|按步骤|最佳实践|保证质量|仔细阅读", re.I)
STOP = set("the and for with this that when use using skill help tools tool are can from how into work workflow workflows 功能 工具 技能 使用 用于".split())


def tokens(text):
    return len(re.findall(r"[A-Za-z0-9_]+|[^\sA-Za-z0-9_]", text))


def score(text):
    seen, rules = set(), set()
    scaffold = size = 0
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*+]|\d+[.)]|#{1,6})\s+", "", line).strip().casefold()
        if not re.search(r"\w", line):
            continue
        weight = tokens(line)
        size += weight
        if HARD.search(line):
            rules.add(line)
        elif line in seen or SCAFFOLD.search(line):
            scaffold += weight
        seen.add(line)
    ratio = scaffold / max(1, size)
    status = ("RETIRE_CANDIDATE" if not rules and ratio >= .70 and size >= 12 else
              "BLOATED" if ratio >= .40 or size >= 2400 else "LEAN")
    return status, len(rules), round(ratio, 3)


def keywords(description):
    text = unicodedata.normalize("NFKC", description[:1800]).casefold()
    # Drop paths, URLs, assignments and credential-like tokens before extracting words.
    text = re.sub(r"(?:api[ _-]?key|bearer|credential|password|secret|token|密钥|密码)\b.*", "", text)
    text = re.sub(r"\S*[\\/:@=0-9_]\S*|\S*(?:sk-|token-|secret-)\S*", " ", text)
    words = set()
    for word in re.findall(r"[a-z]+|[\u3400-\u9fff]+", text):
        if word.isascii():
            if 3 <= len(word) <= 20:
                words.add(re.sub(r"(ing|ed|s)$", "", word) if len(word) > 5 else word)
        else:
            words.update(word[i:i+2] for i in range(len(word)-1))
    return sorted(words - STOP)


def overlaps(skills):
    features = {}
    for item in skills:
        words = set(item["words"])
        features[item["skillKey"]] = (words, words | {w[i:i+2] for w in words if w.isascii()
                                                      for i in range(len(w)-1)})
    matches = []
    for a, b in combinations(skills, 2):
        if a["name"] == b["name"]:
            continue
        wa, fa = features[a["skillKey"]]
        wb, fb = features[b["skillKey"]]
        shared = wa & wb
        if not shared:
            continue
        similarity = len(fa & fb) / len(fa | fb)
        if similarity >= .45:
            matches.append({"a": a["name"], "b": b["name"], "keys": [a["skillKey"], b["skillKey"]],
                            "similarity": round(similarity, 3), "keywords": sorted(shared)[:8]})
    return sorted(matches, key=lambda r: -r["similarity"])


def audit(items, days, coverage):
    live = [i for i in items if i["evidenceLevel"] != "E0_INSTALLED"]
    def eligible(item):
        return item["class"] != "curated" and item["hostEnabled"] is not False

    custom = [i for i in live if eligible(i) and i["class"] == "custom"]
    disabled = [i for i in live if i["hostEnabled"] is False and i["class"] != "curated"]
    catalog = [i for i in items if i["class"] == "curated"]
    by_name = defaultdict(list)
    for item in live:
        by_name[item["name"]].append(item)
    groups, suggestions = [], []

    def suggest(i, kind, reason):
        suggestions.append({"skillKey": i["skillKey"], "proposalType": kind,
                            "baseBundleSha256": i["bundleSha256"], "rationale": reason})

    for name, copies in by_name.items():
        if len(copies) < 2:
            continue
        variants = defaultdict(list)
        for i in copies:
            variants[i["bundleSha256"]].append(i)
        enabled = [i for i in copies if eligible(i)]
        active_kind = None
        if len(enabled) >= 2:
            active_kind = "FORK" if len({i["bundleSha256"] for i in enabled}) > 1 else "IDENTICAL"
        groups.append({"name": name, "activeOnly": len(enabled) == len(copies), "activeKind": active_kind,
                       "includesCatalog": any(i["class"] == "curated" for i in copies), "crossRoot": len({i["sourceAlias"] for i in copies}) > 1,
                       "kind": "FORK" if len(variants) > 1 else "IDENTICAL",
                       "copies": [{"source": i["sourceAlias"], "class": i["class"], "key": i["skillKey"],
                                   "hostEnabled": i["hostEnabled"],
                                   "bundleSha256": i["bundleSha256"]} for i in copies]})
        for same in variants.values():
            for item in [i for i in same if eligible(i)][1:]:
                suggest(item, "DEDUPLICATE", "SAME_BUNDLE")
    order = sorted(live, key=lambda i: (-i["metadataTokens"], i["skillKey"]))
    total = sum(i["metadataTokens"] for i in live)
    zero = [i for i in order if not i["activations"]]
    zombies = [i for i in zero if i["metadataTokens"] * len(live) >= total]
    for i in custom:
        if i["healthStatus"] == "BLOATED":
            suggest(i, "PRUNE", "STATIC_BLOAT")
        if i["healthStatus"] == "RETIRE_CANDIDATE" and not i["activations"]:
            suggest(i, "RETIRE", "SCAFFOLD_NO_SIGNAL")
    for i in zombies:
        if i not in custom:
            continue
        suggest(i, "PROFILE_TOGGLE", "HIGH_METADATA_NO_SIGNAL")
    conflicts = overlaps(live)
    for item in items:
        item.pop("words")
    summary = {"total": len(items), "discovered": len(live), "metadataTokens": total,
               "activeCustomTotal": len(custom), "activeCustomMetadataTokens": sum(i["metadataTokens"] for i in custom),
               "hostDisabledCount": len(disabled), "hostDisabledMetadataTokens": sum(i["metadataTokens"] for i in disabled),
               "catalogCuratedCount": len(catalog), "catalogCuratedMetadataTokens": sum(i["metadataTokens"] for i in catalog),
               "activeIdentical": sum(g["activeKind"] == "IDENTICAL" for g in groups),
               "activeForks": sum(g["activeKind"] == "FORK" for g in groups),
               "bodyTokens": sum(i["bodyTokens"] for i in live),
               "byScope": dict(Counter(i["scope"] for i in items)),
               "byClass": dict(Counter(i["class"] for i in items)),
               "identical": sum(g["kind"] == "IDENTICAL" for g in groups),
               "forks": sum(g["kind"] == "FORK" for g in groups),
               "crossRootIdentical": sum(g["crossRoot"] and g["kind"] == "IDENTICAL" for g in groups),
               "crossRootForks": sum(g["crossRoot"] and g["kind"] == "FORK" for g in groups),
               "backups": sum(i["class"] == "backup" for i in items),
               "overlaps": len(conflicts), "active": len(live)-len(zero),
               "activeNames": len({i["name"] for i in live if i["activations"]}),
               "zero": len(zero), "highContextZero": len(zombies)}
    return {"days": days, "summary": summary, "coverage": coverage,
            "notice": "静态词法估算与触发启发式。日志未见激活不代表未使用。启用状态不证明已注入，E3–E5 见隔离对照。",
            "top15": order[:15], "duplicates": groups, "conflicts": conflicts,
            "backups": [i for i in items if i["class"] == "backup"], "zombies": zombies,
            "zeroSignal": [i["skillKey"] for i in zero], "suggestions": suggestions, "items": items}
