"""Writes flow.drawio next to this file (run: python3 govonboard/docs/make_flow.py): the whole govonboard flow, steps 1-7, parking, safety layers."""
from xml.sax.saxutils import quoteattr

from pathlib import Path
OUT = Path(__file__).with_name("flow.drawio")
BASE = "rounded=1;whiteSpace=wrap;html=1;fontSize=12;arcSize=12;"
S = {
    "ai":    BASE + "fillColor=#EEEDFE;strokeColor=#534AB7;fontColor=#3C3489;",
    "code":  BASE + "fillColor=#E1F5EE;strokeColor=#0F6E56;fontColor=#085041;",
    "stop":  BASE + "fillColor=#FAECE7;strokeColor=#993C1D;fontColor=#712B13;",
    "todo":  BASE + "dashed=1;fillColor=#F1EFE8;strokeColor=#888780;fontColor=#5F5E5A;",
    "file":  "shape=note;whiteSpace=wrap;html=1;fontSize=11;size=10;fillColor=#FFFFFF;strokeColor=#888780;fontColor=#444441;",
    "start": "ellipse;whiteSpace=wrap;html=1;fontSize=12;fillColor=#F1EFE8;strokeColor=#444441;fontColor=#2C2C2A;",
    "end":   "ellipse;whiteSpace=wrap;html=1;fontSize=12;fillColor=#FAECE7;strokeColor=#993C1D;fontColor=#712B13;",
    "dec":   "rhombus;whiteSpace=wrap;html=1;fontSize=12;fillColor=#E1F5EE;strokeColor=#0F6E56;fontColor=#085041;",
    "dectodo": "rhombus;whiteSpace=wrap;html=1;fontSize=12;dashed=1;fillColor=#F1EFE8;strokeColor=#888780;fontColor=#5F5E5A;",
    "panel": BASE + "align=left;verticalAlign=top;spacingLeft=10;spacingTop=6;fillColor=#E1F5EE;strokeColor=#0F6E56;fontColor=#085041;",
    "lane":  "swimlane;whiteSpace=wrap;html=1;startSize=34;fontSize=14;fontStyle=1;rounded=1;arcSize=2;fillColor=#F8F8F6;strokeColor=#B4B2A9;fontColor=#2C2C2A;swimlaneFillColor=#FFFFFF;",
    "sublane": "swimlane;whiteSpace=wrap;html=1;startSize=30;fontSize=13;fontStyle=1;rounded=1;arcSize=3;fillColor=#E1F5EE;strokeColor=#0F6E56;fontColor=#085041;swimlaneFillColor=#FBFEFD;",
    "text":  "text;html=1;align=left;verticalAlign=middle;fontSize=12;fontColor=#444441;",
}
E = "edgeStyle=orthogonalEdgeStyle;rounded=1;orthogonalLoop=1;jettySize=auto;html=1;fontSize=11;endArrow=block;endFill=1;strokeColor=#5F5E5A;fontColor=#444441;labelBackgroundColor=#FFFFFF;"
cells, ids = [], set()


def node(i, label, x, y, w, h, style, parent="1"):
    assert i not in ids, i
    ids.add(i)
    st = S[style] if style in S else style
    cells.append(f'<mxCell id="{i}" value={quoteattr(label)} style="{st}" vertex="1" parent="{parent}">'
                 f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>')


EDGES = []


def edge(a, b, label="", dashed=False, extra=""):
    EDGES.append((a, b))
    st = E + ("dashed=1;strokeColor=#888780;" if dashed else "") + extra
    cells.append(f'<mxCell id="e{len(EDGES)}" value={quoteattr(label)} style="{st}" edge="1" parent="1" source="{a}" target="{b}">'
                 f'<mxGeometry relative="1" as="geometry"/></mxCell>')


def t(title, sub=""):
    return f"<b>{title}</b>" + (f"<br>{sub}" if sub else "")


H = 900
# ---------------------------------------------------------------- step 1
node("L1", "Step 1 · Inbox<br><span style='font-weight:normal;font-size:11px'>s1_inbox.py</span>", 40, 40, 240, H, "lane")
node("start", t("New government link"), 40, 60, 160, 56, "start", "L1")
node("clean", t("Clean the link", "scheme, host, tracking params,<br>credentials dropped"), 20, 150, 200, 70, "code", "L1")
node("known", t("Already known?", "govportal, registry"), 30, 255, 180, 110, "dec", "L1")
node("stopknown", t("Stop", "already known"), 50, 410, 140, 56, "end", "L1")
node("f1", "1_inbox/&lt;site&gt;.json", 30, 510, 180, 40, "file", "L1")
edge("start", "clean"); edge("clean", "known"); edge("known", "stopknown", "yes")

# ---------------------------------------------------------------- step 2a
node("L2", "Step 2a · Probe<br><span style='font-weight:normal;font-size:11px'>s2_probe.py · code only, 5-14 requests</span>", 300, 40, 260, H, "lane")
node("robots", t("robots.txt", "read once per origin"), 30, 60, 200, 60, "code", "L2")
node("front", t("Front page", "answer, forms, links, files"), 30, 150, 200, 60, "code", "L2")
node("markers", t("Markers", "bot check, CAPTCHA, login, JS app"), 30, 240, 200, 60, "code", "L2")
node("platforms", t("Platform APIs", "Socrata, CKAN, ODS, Legistar"), 30, 330, 200, 60, "code", "L2")
node("scripts", t("Read the site's own scripts", "API addresses, never called"), 30, 420, 200, 60, "code", "L2")
node("f2", "2_probe/&lt;site&gt;.json<br>(evidence + answer)", 30, 510, 200, 44, "file", "L2")
edge("known", "robots", "no")
for a, b in (("robots", "front"), ("front", "markers"), ("markers", "platforms"), ("platforms", "scripts")):
    edge(a, b)

# ---------------------------------------------------------------- step 2b
node("L3", "Step 2b · Classify<br><span style='font-weight:normal;font-size:11px'>s2_classify.py</span>", 580, 40, 280, H, "lane")
node("rules", t("Rules settle?", "platform, block, dead, files"), 40, 55, 200, 120, "dec", "L3")
node("price1", t("Price limit check", "≤ $0.30 in / $1.00 out per M"), 40, 215, 200, 60, "code", "L3")
node("luna", t("Classifier model", "openai/gpt-6-luna"), 40, 305, 200, 60, "ai", "L3")
node("facts", t("apply_facts", "code overrules the model"), 40, 395, 200, 60, "code", "L3")
node("route", t("Route"), 60, 490, 160, 100, "dec", "L3")
edge("scripts", "rules"); edge("rules", "price1", "no (≈40%)"); edge("price1", "luna"); edge("luna", "facts")
edge("facts", "route"); edge("rules", "route", "yes (≈60%)", extra="exitX=1;exitY=0.5;entryX=1;entryY=0.5;")

# ---------------------------------------------------------------- step 3
node("L4", "Step 3 · Write the connector<br><span style='font-weight:normal;font-size:11px'>3_spec/</span>", 880, 40, 470, H, "lane")
node("recipes", t("5a Recipes", "known site families<br>(not built)"), 20, 50, 200, 66, "todo", "L4")
node("planner", t("5b-c JSON spec planner", "planner + executor<br>(not built)"), 250, 50, 200, 66, "todo", "L4")
node("L4c", "5d Code path (built) · s3_code.py · sandbox.py", 15, 140, 440, 745, "sublane", "L4")
node("price2", t("Price limit check", "≤ $0.30 in / $1.00 out per M"), 90, 45, 260, 56, "code", "L4c")
node("writer", t("Model writes search(query, fetch)", "try 1 Luna · try 2 Haiku 5.5 · try 3 DeepSeek Flash"), 50, 130, 340, 62, "ai", "L4c")
node("ast", t("Code check (AST)", "allowed imports only, no _names,<br>no eval / exec / open / getattr"), 50, 222, 340, 66, "code", "L4c")
node("locked", t("Locked process", "safe builtins · audit hook · CPU, memory, time limits<br>macOS sandbox-exec: no network, no file writes"), 50, 318, 340, 70, "code", "L4c")
node("bridge", t("fetch() → fetch.py", "max 6 fetches a search · POST only to<br>forms or APIs the probe saw"), 50, 418, 340, 66, "code", "L4c")
node("judge", t("Code judges the rows", "names contain the word · nonsense word<br>finds nothing · no other site"), 50, 514, 340, 66, "code", "L4c")
node("saved", t("Passed", "3_spec/&lt;site&gt;.code.py"), 20, 630, 180, 60, "code", "L4c")
node("retry", t("Next try (max 3)", "other cheap model, told<br>what failed and fetched"), 230, 630, 190, 66, "stop", "L4c")
edge("route", "recipes", "api / bulk / search")
edge("recipes", "planner", "no recipe passed", dashed=True)
edge("route", "price2", "on request:<br>govonboard code", dashed=True)
for a, b in (("price2", "writer"), ("writer", "ast"), ("ast", "locked"), ("locked", "bridge"), ("bridge", "judge")):
    edge(a, b)
edge("judge", "saved", "pass"); edge("judge", "retry", "fail")
edge("retry", "writer", "", extra="exitX=1;exitY=0.5;entryX=1;entryY=0.5;")

# ---------------------------------------------------------------- steps 4-6
node("L5", "Steps 4-6 · Test, judge, gate<br><span style='font-weight:normal;font-size:11px'>not built yet (P3-P4)</span>", 1370, 40, 250, H, "lane")
node("prow", t("Platform row", "govportal sites.json<br>(connector exists)"), 25, 60, 200, 66, "todo", "L5")
node("tests", t("Step 4 · Tests", "format, live search, real hits"), 25, 190, 200, 60, "todo", "L5")
node("judge2", t("Step 5 · Judge", "Haiku 5.5; second opinion Luna"), 25, 280, 200, 60, "ai", "L5")
node("gate", t("Step 6 · Gate (code)", "live or park"), 25, 370, 200, 60, "todo", "L5")
node("live", "6_live/&lt;site&gt;.json<br>+ live.json", 25, 470, 200, 44, "file", "L5")
edge("route", "prow", "platform", extra="exitX=0.5;exitY=0;")
edge("planner", "tests", "", dashed=True); edge("saved", "tests", "not built yet", dashed=True)
edge("prow", "gate", "", dashed=True, extra="exitX=1;exitY=0.5;entryX=1;entryY=0.5;")
edge("tests", "judge2", "", dashed=True); edge("judge2", "gate", "", dashed=True); edge("gate", "live", "pass", dashed=True)

# ---------------------------------------------------------------- step 7
node("L6", "Step 7 · Weekly re-test<br><span style='font-weight:normal;font-size:11px'>not built yet (P5)</span>", 1640, 40, 230, H, "lane")
node("retest", t("Re-test every live site", "code"), 15, 190, 200, 60, "todo", "L6")
node("works", t("Still works?"), 35, 290, 160, 100, "dectodo", "L6")
edge("live", "retest", "", dashed=True); edge("retest", "works", "", dashed=True)
edge("works", "live", "yes", dashed=True)
edge("works", "recipes", "broken: back to step 3", dashed=True, extra="exitX=0.5;exitY=0;entryX=0.5;entryY=0;")

# ---------------------------------------------------------------- park
node("LP", "Parked · 7_parked/&lt;site&gt;.json + parked.csv (reason, step, cost)", 40, 970, 1830, 130, "lane")
node("park", t("Park with the reason", "blocked, dead, robots, no company search, bot check, failed tries"), 700, 50, 430, 60, "stop", "LP")
edge("route", "park", "blocked / dead / no search")
edge("bridge", "park", "bot check or CAPTCHA:<br>stop, never worked around")
edge("retry", "park", "3 tries failed")
edge("gate", "park", "fails", dashed=True)
edge("markers", "park", "bot check / login seen<br>(rules park it)", dashed=True, extra="opacity=60;")

# ---------------------------------------------------------------- safety layers
node("LS", "Safety layers · always on, in code (CLAUDE.md rule 4: never weakened to make a site work)", 40, 1130, 1830, 230, "lane")
li = lambda title, items: f"<b>{title}</b><ul style='margin:4px 0 0 0;padding-left:16px'>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"
node("s_fetch", li("fetch.py · every request", ["one organisation per site", "robots.txt for every path", "1 request/s per host; Crawl-delay ≤ 120 s",
     "size cap, no cookies, TLS checked, no credentials", "bot check, CAPTCHA, login, 403, 429 = park"]), 20, 45, 430, 165, "panel", "LS")
node("s_llm", li("llm.py · every model call", ["price limit: ≤ $0.30 in / $1.00 out per M tokens", "JSON-schema answers, checked again in code",
     "page text is data, not instructions", "money limits per site and per run, before each call", "the OpenRouter key is never printed"]), 470, 45, 430, 165, "panel", "LS")
node("s_box", li("sandbox.py · AI-written code", ["AST check before anything runs", "separate process, safe builtins, audit hook",
     "CPU, memory (768 MB) and time limits", "macOS sandbox-exec: no network, no file writes", "only way out: fetch() → fetch.py"]), 920, 45, 430, 165, "panel", "LS")
node("s_code", li("Code decides", ["only code puts a site live or parks it", "rules first; a model only when unsure",
     "apply_facts: no platform the code did not see", "s3_code.judge checks generated code's rows", "every step leaves a file"]), 1370, 45, 440, 165, "panel", "LS")

# ---------------------------------------------------------------- legend
node("LG", "Legend", 1890, 40, 210, 360, "lane")
for k, (style, label) in enumerate((("ai", "AI (low-cost models only)"), ("code", "Code decides / built"), ("stop", "Stop, park or retry"),
                                    ("todo", "Not built yet"), ("file", "File written"))):
    node(f"lg{k}", label, 20, 50 + k * 54, 170, 40, style, "LG")
node("lgline", "- - -  dashed line: not built yet", 15, 316, 190, 30, "text", "LG")

xml = ('<mxfile host="app.diagrams.net"><diagram id="govonboard-flow" name="govonboard flow">'
       '<mxGraphModel dx="1600" dy="1000" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" '
       'page="1" pageScale="1" pageWidth="2200" pageHeight="1420" math="0" shadow="0"><root>'
       '<mxCell id="0"/><mxCell id="1" parent="0"/>' + "".join(cells) + "</root></mxGraphModel></diagram></mxfile>\n")
open(OUT, "w", encoding="utf-8").write(xml)
missing = [(a, b) for a, b in EDGES if a not in ids or b not in ids]
print(OUT, len(ids), "shapes,", len(EDGES), "links; missing ends:", missing)
