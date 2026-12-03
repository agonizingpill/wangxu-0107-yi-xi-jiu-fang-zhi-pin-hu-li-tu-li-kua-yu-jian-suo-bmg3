"""Find reviewed scoped terms with lexical ranks, exact phrase evidence and cache freshness."""
from collections import Counter
import json
from math import log
import re
from unicodedata import normalize

from runtime.errors import BusinessError

from domain import care_rules, glossary, intakes
from domain.contracts import digest, found, packed, reference, word

CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]+")
WORDS = re.compile(r"[a-z0-9]+|[\u3040-\u30ff\u3400-\u9fff]+", re.I)
STOP = {"a", "an", "and", "at", "can", "do", "for", "how", "i", "is", "of", "the", "to", "we", "what"}


def terms(text):
    words = WORDS.findall(normalize("NFKC", text).casefold())
    result = []
    for token in words:
        if CJK.fullmatch(token):
            result.extend(token)
            result.extend(token[i:i + 2] for i in range(len(token) - 1))
        elif token not in STOP:
            result.append(token)
    return result


def catalogue(conn, accession, locale):
    rows = glossary.rows(conn, locale)
    version = digest([list(locale), care_rules.version_parts(conn, accession),
                      [(row["code"], row["edition"], row["publication_seq"]) for row in rows]])
    return rows, version


def vector(row):
    components = [row["phrase"], row["phrase"], " ".join(row["aliases"]), row["wording"], row["label_mark"]]
    return Counter(terms(" ".join(components)))


def score(rows, query):
    tokens = set(terms(query))
    if not tokens or not rows:
        return []
    documents = [vector(row) for row in rows]
    lengths = [sum(doc.values()) for doc in documents]
    average = (sum(lengths) / len(lengths)) or 1
    df = Counter(key for doc in documents for key in tokens & doc.keys())
    normalized = normalize("NFKC", query).strip().casefold()
    ranked = []
    for row, doc, length in zip(rows, documents, lengths, strict=True):
        common = tokens & doc.keys()
        if not common:
            continue
        strength = 0.0
        for token in sorted(common):
            inverse = log(1 + (len(rows) - df[token] + .5) / (df[token] + .5))
            freq = doc[token]
            strength += inverse * 2.2 * freq / (freq + 1.2 * (.25 + .75 * length / average))
        phrases = [row["phrase"].casefold(), *row["aliases"]]
        exact = normalized in phrases
        if exact:
            strength += 3
        ranked.append({"term": row["code"], "edition": row["edition"], "action": row["action"],
                       "score": round(strength, 6), "matched": sorted(common), "exact": exact,
                       "wording": row["wording"], "source_ref": row["source_ref"], "review_ref": row["review_ref"]})
    return sorted(ranked, key=lambda row: (-row["score"], row["term"]))[:5]


def fresh(conn, code):
    recorded = lookup(conn, code)
    intake = intakes.record(conn, recorded["accession"])
    locale = (intake["jurisdiction"], recorded["source_language"], recorded["target_language"])
    if intake["source_language"] != recorded["source_language"]:
        raise BusinessError("Intake label context changed; renew the lookup", code="lookup_stale")
    _, live = catalogue(conn, intake, locale)
    if recorded["version_digest"] != live:
        raise BusinessError("Intake constraints or glossary edition changed; renew the lookup", code="lookup_stale")
    return recorded, intake, locale


def lookup(conn, code):
    row = found(conn, "SELECT * FROM lookup_sessions WHERE code=?", (code,), "Glossary lookup not found", "lookup_missing")
    row["hits"] = json.loads(row["hits"])
    return row


def filters(role, hits):
    if role != "viewer":
        return hits
    return [{key: row[key] for key in ("term", "edition", "action", "score", "wording", "care_status")} for row in hits]


def run_query(conn, intake, locale, query, lookup_code, role):
    """Rank the current catalogue for one query and persist a new lookup session."""
    entries, version = catalogue(conn, intake, locale)
    key = digest([intake["code"], query.casefold(), version])
    hit = conn.execute("SELECT found FROM lookup_cache WHERE cache_key=?", (key,)).fetchone()
    if hit:
        matches = json.loads(hit["found"])
    else:
        matches = score(entries, query)
        for match in matches:
            match["care_status"] = care_rules.inspect(conn, intake, match["action"])["status"]
        conn.execute("INSERT INTO lookup_cache VALUES (?,?,?,?,?)",
                     (key, intake["code"], query, packed(matches), version))
    first = matches[0] if matches else None
    separated = first and (len(matches) == 1 or first["score"] - matches[1]["score"] >= .8)
    proposed = first["term"] if separated else None
    conn.execute(
        "INSERT INTO lookup_sessions(code,accession,query,source_language,target_language,version_digest,hits,"
        "selected_term,manual_selection) VALUES (?,?,?,?,?,?,?,?,0)",
        (lookup_code, intake["code"], query, locale[1], locale[2], version, packed(matches), proposed),
    )
    return {"lookup": lookup_code, "results": filters(role, matches), "cache_hit": bool(hit),
            "status": "found" if proposed else "choose_term" if matches else "no_reviewed_match",
            "selected_term": proposed, "version_digest": version}


def search(conn, body, role):
    code = reference(body, "accession")
    lookup_code = reference(body, "lookup")
    query = word(body, "query", minimum=2, maximum=220)
    intake = intakes.record(conn, code)
    locale = intakes.linked_glossary_scope(intake, body)
    return run_query(conn, intake, locale, query, lookup_code, role)


def renewal_response(conn, prior_code, role, link):
    renewed_code = link["renewed_lookup"]
    renewed = lookup(conn, renewed_code)
    renewed["hits"] = filters(role, renewed["hits"])
    status = ("found" if renewed["selected_term"] else
              "choose_term" if renewed["hits"] else "no_reviewed_match")
    return {"lookup": renewed_code, "results": renewed["hits"], "cache_hit": True,
            "status": status, "selected_term": renewed["selected_term"],
            "version_digest": renewed["version_digest"], "renewed_from": prior_code,
            "already_renewed": True}


def carried_selection(conn, prior, intake, locale, new_code):
    """A human choice carries over only while it stays candidate, same edition and still permitted."""
    chosen = prior["selected_term"]
    if not chosen or not prior["manual_selection"]:
        return None
    prior_hit = next((item for item in prior["hits"] if item["term"] == chosen), None)
    renewed = lookup(conn, new_code)
    candidate = next((item for item in renewed["hits"] if item["term"] == chosen), None)
    if prior_hit is None or candidate is None:
        return None
    if candidate["edition"] != prior_hit["edition"]:
        return None
    if care_rules.inspect(conn, intake, candidate["action"])["status"] != "supported":
        return None
    return chosen


def renew(conn, body, role):
    """Continue a stale lookup: rerun its query against the latest material under a new code."""
    prior_code = reference(body, "lookup")
    new_code = reference(body, "renewed_lookup")
    prior = lookup(conn, prior_code)
    if conn.execute(
        "SELECT 1 FROM lookup_renewals WHERE renewed_lookup=? AND prior_lookup<>?",
        (new_code, prior_code),
    ).fetchone():
        raise BusinessError("The renewed lookup reference already continues another lookup", code="renewal_conflict")
    existing = conn.execute(
        "SELECT renewed_lookup FROM lookup_renewals WHERE prior_lookup=?", (prior_code,),
    ).fetchone()
    if existing and existing["renewed_lookup"] is not None:
        return renewal_response(conn, prior_code, role, existing)
    # Atomically claim the prior lookup. A second concurrent continuation loses here and waits
    # for the winner inside the same write lock, so one old lookup produces exactly one new lookup.
    claimed = conn.execute(
        "INSERT OR IGNORE INTO lookup_renewals(prior_lookup,renewed_lookup) VALUES (?,NULL)",
        (prior_code,),
    ).rowcount == 1
    if not claimed:
        link = conn.execute(
            "SELECT renewed_lookup FROM lookup_renewals WHERE prior_lookup=?", (prior_code,),
        ).fetchone()
        if link["renewed_lookup"] is None:
            raise BusinessError("A continuation of this lookup is already in progress", code="renewal_in_progress")
        return renewal_response(conn, prior_code, role, link)
    intake = intakes.record(conn, prior["accession"])
    if intake["source_language"] != prior["source_language"]:
        raise BusinessError("Intake label context changed; open a new lookup", code="lookup_stale")
    locale = (intake["jurisdiction"], prior["source_language"], prior["target_language"])
    outcome = run_query(conn, intake, locale, prior["query"], new_code, role)
    if prior["selected_term"]:
        carried = carried_selection(conn, prior, intake, locale, new_code)
        if carried:
            conn.execute(
                "UPDATE lookup_sessions SET selected_term=?, manual_selection=1 WHERE code=?",
                (carried, new_code),
            )
            outcome["selected_term"] = carried
            outcome["selection"] = "carried"
            outcome["status"] = "found"
        else:
            conn.execute(
                "UPDATE lookup_sessions SET selected_term=NULL, manual_selection=0 WHERE code=?",
                (new_code,),
            )
            outcome["selected_term"] = None
            outcome["selection"] = "reselect"
            outcome["status"] = "choose_term" if outcome["results"] else "no_reviewed_match"
    else:
        outcome["selection"] = "proposed" if outcome["selected_term"] else "reselect"
    conn.execute("UPDATE lookup_renewals SET renewed_lookup=? WHERE prior_lookup=?", (new_code, prior_code))
    outcome["renewed_from"] = prior_code
    outcome["already_renewed"] = False
    return outcome


def select(conn, body, _role):
    code = reference(body, "lookup")
    selected = reference(body, "term")
    record, _, _ = fresh(conn, code)
    if selected not in {candidate["term"] for candidate in record["hits"]}:
        raise BusinessError("Select only a returned reviewed translation", code="selection_missing")
    if conn.execute("SELECT 1 FROM care_packets WHERE lookup_code=?", (code,)).fetchone():
        raise BusinessError("An issued evidence packet fixes the selected glossary term", code="selection_frozen")
    conn.execute("UPDATE lookup_sessions SET selected_term=?, manual_selection=1 WHERE code=?", (selected, code))
    return {"lookup": code, "selected_term": selected, "manual_selection": True}


def detail(conn, body, role):
    code = reference(body, "lookup")
    selected, _, _ = fresh(conn, code)
    selected["hits"] = filters(role, selected["hits"])
    return selected


def source_quote(conn, body, role):
    recorded, intake, locale = fresh(conn, reference(body, "lookup"))
    term_code = reference(body, "term")
    selected = next((row for row in recorded["hits"] if row["term"] == term_code), None)
    if selected is None:
        raise BusinessError("Requested quote was not retrieved for this intake", code="selection_missing")
    permitted = care_rules.inspect(conn, intake, selected["action"])
    return {"lookup": recorded["code"], "locale": list(locale), "care_status": permitted["status"],
            "quote": filters(role, [selected])[0]}
