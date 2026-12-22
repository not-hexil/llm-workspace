"""Builds tasks/extraction.yaml (12 tasks). Run from bench/: python3 fixtures/extraction/build.py

Every passage states its facts explicitly; the gold set contains only facts stated in the text, following the
rules in INSTRUCTIONS. Grading (bench.py grade_extract) compares (name, type) entities and
(source, relation, target) triples after lower-casing and removing whitespace.
"""
from pathlib import Path

import yaml

INSTRUCTIONS = """Extract the entities and relations from the text below as JSON.

Entity types (use exactly these): person, organization, product, location, vulnerability.
Relations (use exactly these, directed source -> target):
  works_at (person -> organization): current job or role only, not former employers
  founded (person -> organization)
  owns (organization -> organization): parent company, subsidiary, or completed acquisition
  invested_in (organization -> organization)
  headquartered_in (organization -> location): headquarters, "based in" or "X-based"; not "registered in",
    "has an office in" or a plant
  develops (person or organization -> product): builds, makes or maintains it now
  depends_on (product -> product): uses, builds on or requires it
  affects (vulnerability -> product)
  reported (person or organization -> vulnerability): found, reported or disclosed it
  located_in (location -> location): e.g. a city in a country, only when the text says so ("Dublin, Ireland" counts)
Rules:
  - Use each name exactly as written at its most complete mention, without titles (Dr., Mr.) or descriptors.
  - Extract only facts stated in the text: no inferred, transitive, denied or past relations.
  - A founder who still works at the company gets both founded and works_at, if the text says both.
  - Do not extract a location that is only part of an organization's name.
  - Include every named entity even if it has no relation.
Return only one JSON object in a ```json fenced block:
{"entities": [{"name": "...", "type": "..."}], "relations": [{"source": "...", "relation": "...", "target": "..."}]}

Text:
"""

P, O, PR, L, V = "person", "organization", "product", "location", "vulnerability"

TASKS = [
    ("ex-01-acquisition",
     "Lumora Systems, the Oslo-based maker of the Prism observability platform, said on Tuesday that Halden Group "
     "has completed its acquisition of the company for $410 million. Lumora was founded in 2019 by Ingrid Solberg and "
     "Marcus Ehlert, who previously worked at Contoso Cloud. Solberg remains chief executive of Lumora. Ehlert left last "
     "year and founded Kiln Robotics, where he is chief technology officer. Halden Group, headquartered in Rotterdam, "
     "also owns the database vendor Vertex Labs, which makes VertexDB.",
     [("Lumora Systems", O), ("Oslo", L), ("Prism", PR), ("Halden Group", O), ("Ingrid Solberg", P), ("Marcus Ehlert", P),
      ("Contoso Cloud", O), ("Kiln Robotics", O), ("Rotterdam", L), ("Vertex Labs", O), ("VertexDB", PR)],
     [("Lumora Systems", "headquartered_in", "Oslo"), ("Lumora Systems", "develops", "Prism"),
      ("Halden Group", "owns", "Lumora Systems"), ("Ingrid Solberg", "founded", "Lumora Systems"),
      ("Marcus Ehlert", "founded", "Lumora Systems"), ("Ingrid Solberg", "works_at", "Lumora Systems"),
      ("Marcus Ehlert", "founded", "Kiln Robotics"), ("Marcus Ehlert", "works_at", "Kiln Robotics"),
      ("Halden Group", "headquartered_in", "Rotterdam"), ("Halden Group", "owns", "Vertex Labs"),
      ("Vertex Labs", "develops", "VertexDB")]),

    ("ex-02-advisory",
     "CVE-2026-31337 is a heap overflow in the TIFF decoder of libpixel, the image library maintained by the Pixel "
     "Foundation. It affects libpixel and two applications that bundle it, PhotoDesk and Thumbor-NG; both depend on "
     "libpixel. The bug was reported by Wen Zhou, a researcher at Northgate Security, and independently by the Project "
     "Zero team. A second issue, CVE-2026-31338, is a denial of service that affects only libpixel. The Pixel "
     "Foundation, based in Zurich, released fixes on December 2.",
     [("CVE-2026-31337", V), ("libpixel", PR), ("Pixel Foundation", O), ("PhotoDesk", PR), ("Thumbor-NG", PR),
      ("Wen Zhou", P), ("Northgate Security", O), ("Project Zero", O), ("CVE-2026-31338", V), ("Zurich", L)],
     [("Pixel Foundation", "develops", "libpixel"), ("CVE-2026-31337", "affects", "libpixel"),
      ("CVE-2026-31337", "affects", "PhotoDesk"), ("CVE-2026-31337", "affects", "Thumbor-NG"),
      ("PhotoDesk", "depends_on", "libpixel"), ("Thumbor-NG", "depends_on", "libpixel"),
      ("Wen Zhou", "reported", "CVE-2026-31337"), ("Wen Zhou", "works_at", "Northgate Security"),
      ("Project Zero", "reported", "CVE-2026-31337"), ("CVE-2026-31338", "affects", "libpixel"),
      ("Pixel Foundation", "headquartered_in", "Zurich")]),

    ("ex-03-dependencies",
     "The checkout service Tillr depends on three internal libraries: ledgerkit for double-entry bookkeeping, fxrates "
     "for currency conversion and authz-go for permission checks. ledgerkit in turn depends on pgx, a database driver "
     "maintained by Jack Christensen. fxrates has no dependencies. Tillr, ledgerkit and fxrates are developed by "
     "Brightline Retail; authz-go is developed by the vendor Kestrel Identity.",
     [("Tillr", PR), ("ledgerkit", PR), ("fxrates", PR), ("authz-go", PR), ("pgx", PR), ("Jack Christensen", P),
      ("Brightline Retail", O), ("Kestrel Identity", O)],
     [("Tillr", "depends_on", "ledgerkit"), ("Tillr", "depends_on", "fxrates"), ("Tillr", "depends_on", "authz-go"),
      ("ledgerkit", "depends_on", "pgx"), ("Jack Christensen", "develops", "pgx"),
      ("Brightline Retail", "develops", "Tillr"), ("Brightline Retail", "develops", "ledgerkit"),
      ("Brightline Retail", "develops", "fxrates"), ("Kestrel Identity", "develops", "authz-go")]),

    ("ex-04-people",
     "After eight years at Arcturus Bank, Daniel Okoye joined the fintech startup Fernpay as chief risk officer in "
     "March. Fernpay's chief executive, Sofia Marín, co-founded the company in 2021 with Rahul Mehta, who now leads "
     "engineering at Fernpay. The company is headquartered in Lisbon and has an office in Nairobi. Okoye replaces Claire "
     "Dubois. Dubois now works at Arcturus Bank. Fernpay's investors include Northwind Ventures and Sapphire Capital.",
     [("Arcturus Bank", O), ("Daniel Okoye", P), ("Fernpay", O), ("Sofia Marín", P), ("Rahul Mehta", P),
      ("Lisbon", L), ("Nairobi", L), ("Claire Dubois", P), ("Northwind Ventures", O), ("Sapphire Capital", O)],
     [("Daniel Okoye", "works_at", "Fernpay"), ("Sofia Marín", "works_at", "Fernpay"), ("Sofia Marín", "founded", "Fernpay"),
      ("Rahul Mehta", "founded", "Fernpay"), ("Rahul Mehta", "works_at", "Fernpay"),
      ("Fernpay", "headquartered_in", "Lisbon"), ("Claire Dubois", "works_at", "Arcturus Bank"),
      ("Northwind Ventures", "invested_in", "Fernpay"), ("Sapphire Capital", "invested_in", "Fernpay")]),

    ("ex-05-incident",
     "At 09:14 UTC the Helios API, built and run by Corvid Analytics, began returning errors after a configuration "
     "push to Quadrant Resolve, the DNS service developed by Quadrant Networks. The Helios API depends on Quadrant "
     "Resolve and on the Talos message broker; Talos was unaffected. Corvid's on-call engineer, Mei Lin, switched the "
     "Helios API to a backup resolver at 09:31. Corvid Analytics is headquartered in Austin. Quadrant Networks, a "
     "subsidiary of Ostrava Networks, published a postmortem the next day.",
     [("Helios API", PR), ("Corvid Analytics", O), ("Quadrant Resolve", PR), ("Quadrant Networks", O), ("Talos", PR),
      ("Mei Lin", P), ("Austin", L), ("Ostrava Networks", O)],
     [("Corvid Analytics", "develops", "Helios API"), ("Quadrant Networks", "develops", "Quadrant Resolve"),
      ("Helios API", "depends_on", "Quadrant Resolve"), ("Helios API", "depends_on", "Talos"),
      ("Mei Lin", "works_at", "Corvid Analytics"), ("Corvid Analytics", "headquartered_in", "Austin"),
      ("Ostrava Networks", "owns", "Quadrant Networks")]),

    ("ex-06-research",
     "We present Sparrow, a compiler for sparse tensor programs. Sparrow was developed by Elena Petrova and Kwame "
     "Mensah, both at the University of Toronto, together with Tomoko Sato of Kyoto University, with funding from the "
     "Lumen Institute. Sparrow builds on the MLIR framework. Evaluated on 40 workloads, it is 2.3 times faster than TACO.",
     [("Sparrow", PR), ("Elena Petrova", P), ("Kwame Mensah", P), ("University of Toronto", O), ("Tomoko Sato", P),
      ("Kyoto University", O), ("Lumen Institute", O), ("MLIR", PR), ("TACO", PR)],
     [("Elena Petrova", "develops", "Sparrow"), ("Kwame Mensah", "develops", "Sparrow"), ("Tomoko Sato", "develops", "Sparrow"),
      ("Elena Petrova", "works_at", "University of Toronto"), ("Kwame Mensah", "works_at", "University of Toronto"),
      ("Tomoko Sato", "works_at", "Kyoto University"), ("Sparrow", "depends_on", "MLIR")]),

    ("ex-07-supply-chain",
     "Veltra Motors builds the E9, its electric scooter, at a plant in Brno. The E9 uses the CellPack 40 battery made by "
     "Harbin Volt and the DriveOne controller made by Ardent Electronics. Ardent Electronics is owned by the conglomerate "
     "Mikawa Holdings, which is headquartered in Nagoya. Veltra's chief executive, Petra Novák, said a second plant in "
     "Gdańsk will open in 2027.",
     [("Veltra Motors", O), ("E9", PR), ("Brno", L), ("CellPack 40", PR), ("Harbin Volt", O), ("DriveOne", PR),
      ("Ardent Electronics", O), ("Mikawa Holdings", O), ("Nagoya", L), ("Petra Novák", P), ("Gdańsk", L)],
     [("Veltra Motors", "develops", "E9"), ("Harbin Volt", "develops", "CellPack 40"), ("Ardent Electronics", "develops", "DriveOne"),
      ("E9", "depends_on", "CellPack 40"), ("E9", "depends_on", "DriveOne"), ("Mikawa Holdings", "owns", "Ardent Electronics"),
      ("Mikawa Holdings", "headquartered_in", "Nagoya"), ("Petra Novák", "works_at", "Veltra Motors")]),

    ("ex-08-open-source",
     "The static site generator Quill moved from Nimbus Labs to the Open Tools Foundation in October, and the "
     "foundation now maintains it. Quill's lead maintainer, Aarav Shah, now works at the Open Tools Foundation; "
     "co-maintainer Lucía Romero stayed at Nimbus Labs and still maintains Quill. Quill depends on the templating engine "
     "Inkwell and on Prismjs for syntax highlighting. The Open Tools Foundation, registered in Delaware, also maintains "
     "Inkwell.",
     [("Quill", PR), ("Nimbus Labs", O), ("Open Tools Foundation", O), ("Aarav Shah", P), ("Lucía Romero", P),
      ("Inkwell", PR), ("Prismjs", PR), ("Delaware", L)],
     [("Open Tools Foundation", "develops", "Quill"), ("Aarav Shah", "works_at", "Open Tools Foundation"),
      ("Aarav Shah", "develops", "Quill"), ("Lucía Romero", "works_at", "Nimbus Labs"), ("Lucía Romero", "develops", "Quill"),
      ("Quill", "depends_on", "Inkwell"), ("Quill", "depends_on", "Prismjs"), ("Open Tools Foundation", "develops", "Inkwell")]),

    ("ex-09-funding",
     "Stellan Capital led a $60 million Series C in Orbis Health, the Boston-based developer of the CareLoop "
     "patient-monitoring app. Existing investor Meridian Partners also invested in the round. Orbis Health was founded "
     "by Dr. Hannah Weiss, a former surgeon at Boston General Hospital, and is run today by chief executive Luis Ortega. "
     "CareLoop runs on Atlas, a data platform that Orbis Health builds in-house; Atlas depends on the FrostDB warehouse.",
     [("Stellan Capital", O), ("Orbis Health", O), ("Boston", L), ("CareLoop", PR), ("Meridian Partners", O),
      ("Hannah Weiss", P), ("Boston General Hospital", O), ("Luis Ortega", P), ("Atlas", PR), ("FrostDB", PR)],
     [("Stellan Capital", "invested_in", "Orbis Health"), ("Meridian Partners", "invested_in", "Orbis Health"),
      ("Orbis Health", "headquartered_in", "Boston"), ("Orbis Health", "develops", "CareLoop"),
      ("Orbis Health", "develops", "Atlas"), ("Hannah Weiss", "founded", "Orbis Health"),
      ("Luis Ortega", "works_at", "Orbis Health"), ("CareLoop", "depends_on", "Atlas"), ("Atlas", "depends_on", "FrostDB")]),

    ("ex-10-cloud-region",
     "Strata Cloud, headquartered in Dublin, Ireland, opened its first South American region in São Paulo, Brazil. The "
     "region launches with Strata Compute and Strata Object Storage, both developed by Strata Cloud. Strata Object "
     "Storage depends on Keystone, the company's internal metadata service, which Strata Cloud also develops. The "
     "launch was led by Strata Cloud's regional director, Beatriz Costa, who joined from Telvia in 2024.",
     [("Strata Cloud", O), ("Dublin", L), ("Ireland", L), ("São Paulo", L), ("Brazil", L), ("Strata Compute", PR),
      ("Strata Object Storage", PR), ("Keystone", PR), ("Beatriz Costa", P), ("Telvia", O)],
     [("Strata Cloud", "headquartered_in", "Dublin"), ("Dublin", "located_in", "Ireland"), ("São Paulo", "located_in", "Brazil"),
      ("Strata Cloud", "develops", "Strata Compute"), ("Strata Cloud", "develops", "Strata Object Storage"),
      ("Strata Cloud", "develops", "Keystone"), ("Strata Object Storage", "depends_on", "Keystone"),
      ("Beatriz Costa", "works_at", "Strata Cloud")]),

    ("ex-11-denial",
     "Rowan Tech said its rival Pinecrest Software will not acquire it, denying a report in the Daily Ledger. Rowan "
     "Tech's founder, Ollie Grant, said the company will stay independent. Pinecrest Software, which makes the "
     "BudgetBee accounting app, is headquartered in Leeds. Rowan Tech makes Tallyho, an invoicing tool that depends on "
     "BudgetBee.",
     [("Rowan Tech", O), ("Pinecrest Software", O), ("Daily Ledger", O), ("Ollie Grant", P), ("BudgetBee", PR),
      ("Leeds", L), ("Tallyho", PR)],
     [("Ollie Grant", "founded", "Rowan Tech"), ("Pinecrest Software", "develops", "BudgetBee"),
      ("Pinecrest Software", "headquartered_in", "Leeds"), ("Rowan Tech", "develops", "Tallyho"),
      ("Tallyho", "depends_on", "BudgetBee")]),

    ("ex-12-vuln-chain",
     "Cobalt Labs disclosed two flaws in GateKeeper, the VPN appliance developed by Torrent Networks. "
     "CVE-2026-50211 is an authentication bypass that affects GateKeeper. CVE-2026-50212 is a path traversal that "
     "affects both GateKeeper and its embedded web server, Lighthttpd-T, which Torrent Networks also develops. "
     "GateKeeper depends on Lighthttpd-T. Ivan Petrov of Cobalt Labs found both flaws, according to Cobalt Labs' head of "
     "research, Yara Haddad. Torrent Networks, headquartered in Haifa, said patches are available.",
     [("Cobalt Labs", O), ("GateKeeper", PR), ("Torrent Networks", O), ("CVE-2026-50211", V), ("CVE-2026-50212", V),
      ("Lighthttpd-T", PR), ("Ivan Petrov", P), ("Yara Haddad", P), ("Haifa", L)],
     [("Torrent Networks", "develops", "GateKeeper"), ("Torrent Networks", "develops", "Lighthttpd-T"),
      ("CVE-2026-50211", "affects", "GateKeeper"), ("CVE-2026-50212", "affects", "GateKeeper"),
      ("CVE-2026-50212", "affects", "Lighthttpd-T"), ("GateKeeper", "depends_on", "Lighthttpd-T"),
      ("Cobalt Labs", "reported", "CVE-2026-50211"), ("Cobalt Labs", "reported", "CVE-2026-50212"),
      ("Ivan Petrov", "reported", "CVE-2026-50211"), ("Ivan Petrov", "reported", "CVE-2026-50212"),
      ("Ivan Petrov", "works_at", "Cobalt Labs"), ("Yara Haddad", "works_at", "Cobalt Labs"),
      ("Torrent Networks", "headquartered_in", "Haifa")]),
]


def main() -> None:
    out = {"tasks": []}
    for tid, text, ents, rels in TASKS:
        names = {n for n, _ in ents}
        for s, r, t in rels:
            assert s in names and t in names, (tid, s, t)
            assert s in text or s.split()[0] in text, (tid, s)
        for n, _ in ents:
            assert n in text, (tid, n)
        out["tasks"].append({"id": tid, "prompt": INSTRUCTIONS + text,
                             "gold": {"entities": [{"name": n, "type": ty} for n, ty in ents],
                                      "relations": [{"source": s, "relation": r, "target": t} for s, r, t in rels]}})
    header = ("# extraction — entities and relations as JSON against gold labels (12 tasks).\n"
              "# Generated by fixtures/extraction/build.py; edit that file, not this one.\n"
              "# Category settings: ctx 32768, max_tokens 8192, effort low. Score = F1 over entities + relations.\n")
    Path("tasks/extraction.yaml").write_text(header + yaml.safe_dump(out, allow_unicode=True, sort_keys=False, width=120))
    print(len(out["tasks"]), "tasks,", sum(len(e) + len(r) for _, _, e, r in TASKS), "gold items")


if __name__ == "__main__":
    main()
