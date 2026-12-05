#!/usr/bin/env python3
"""Full-flow task: a bilingual (AR/EN) multi-page static vet-clinic website, produced by ONE gated Gemini call.

  fullflow_site.py prepare --pricing-sha256 H     (no network) creates the 2 PENDING approvals
  fullflow_site.py run     --pricing-sha256 H --i-approve-one-live-call   (after YOU approved both)

Same gates as fullflow_live.py (owner self-review). The model returns Python modules whose only content is a
FILES dict of plain string literals + a unittest file; tests run in the sandbox. Model code is never executed
on the host: `assemble` reads the literals with ast.literal_eval.
"""
import argparse, ast, json, re, sys
from pathlib import Path

import fullflow_live as live
import fullflow_live_save as save
from software_factory import experimental_full_flow as ff
from software_factory.secret_redaction import install_script_guards

IDEA = ("Create a professional bilingual (Arabic RTL and English LTR) static multi-page website for "
        "Dr. Abrar Mohamed Abdelrazek, a veterinarian, presenting her profile and her services for animals and pets. "
        "Pages per language: Home, Services, Contact. Contact data are placeholders only.")

BRIEF = """DESIGN BRIEF (follow exactly).
Deliver static files only, as Python modules that hold string literals, plus unit tests.
FILES (exactly these four plus the test file):
 assets.py   -> FILES = {"style.css": "..."}
 site_ar.py  -> FILES = {"ar/index.html": "...", "ar/services.html": "...", "ar/contact.html": "..."}
 site_en.py  -> FILES = {"en/index.html": "...", "en/services.html": "...", "en/contact.html": "..."}
 test_site.py (unittest, stdlib only; `import assets, site_ar, site_en`).
Each module must contain ONLY one assignment `FILES = {...}`: a dict literal of plain (triple-quoted) string literals. No f-strings, no concatenation, no variables, no computation, no imports, no functions.
Reply with ONLY the four files as plain-text blocks, each exactly like this (no JSON, no markdown fences, no text outside the blocks, no escaping of any kind):
=== FILE: assets.py ===
<file content exactly as it should be saved>
=== END FILE ===
Write the Python modules as plain source: HTML/CSS go inside triple-quoted strings with normal newlines and quotes (do NOT write backslash-escapes such as \\n or \\"). Write Arabic letters literally (UTF-8). Size limits: style.css <= 6 KB, each page <= 4 KB, each Python file <= 15 KB: keep copy concise.
VISUAL SYSTEM. Style: calm, caring, trustworthy veterinary clinic; soft rounded cards (radius 16-24px), subtle shadows, generous spacing. Tokens as CSS variables: --bg #F0FDFA; --fg #134E4A; --muted #475569; --card #FFFFFF; --border #99F6E4; --primary #0D9488; --on-primary #04201D; --accent #EA580C; --on-accent #1A0A02; --footer-bg #134E4A. Buttons: primary = --primary background with --on-primary text; call-to-action = --accent background with --on-accent text (never white text on these). Fonts: system stacks only, no external fonts or resources: Arabic body font-family Tahoma, "Segoe UI", "Noto Sans Arabic", Arial, sans-serif; English "Segoe UI", "Helvetica Neue", Arial, sans-serif. Base 17px, line-height 1.7, h1 clamp(2rem,5vw,3.2rem), h2 1.75rem, h3 1.25rem, weight 700 for headings. One stylesheet serves both directions: use CSS logical properties (margin-inline, padding-inline, text-align:start, inset-inline) and no left/right.
LAYOUT (every page): skip link to #main; header with clinic name text logo, nav (Home, Services, Contact; current page has aria-current="page"), and a language-switch link to the same page in the other language (lang/hreflang attributes); <main id="main">; footer (dark --footer-bg) with name, placeholders and copyright without a year.
HOME: hero (h1 doctor name + subtitle "Veterinarian - care for animals and pets", short intro, accent CTA button to Contact); three value cards (Gentle care, Clear communication, Prevention first); services preview (4 cards linking to Services); closing CTA band.
SERVICES: six cards, each with a small inline SVG icon (aria-hidden, no emoji): general check-ups, vaccinations, parasite prevention and control, minor treatments and first aid, nutrition advice, follow-up care. Two plain sentences each, no medical claims, no promises. Then "How a visit works" in three numbered steps (book, examination and advice, follow-up).
CONTACT: no form and no script. A definition list with bracket placeholders only: Arabic pages [رقم الهاتف] [واتساب] [العنوان] [ساعات العمل] [البريد الإلكتروني]; English pages [Phone] [WhatsApp] [Address] [Working hours] [Email]. A note that details will be completed by the clinic.
RULES. Never invent phone numbers, addresses, prices, years of experience, certificates, awards, testimonials or statistics. No http:// or https:// anywhere, no <script>, no emoji, no external images. All internal links relative and valid (pages link as index.html, services.html, contact.html; stylesheet as ../style.css; language switch as ../en/ or ../ar/ plus the page name). Each page: <!DOCTYPE html>, <html lang dir>, meta charset and viewport, <title>, exactly one h1, landmarks (header, nav, main, footer).
CSS MUST INCLUDE: :focus-visible outline 3px, prefers-reduced-motion block, mobile-first with @media (min-width: 768px) and (min-width: 1024px), buttons and nav links with min-height 44px, no horizontal scroll, hover transitions 150-250ms, visible link underline in body text.
TESTS (test_site.py): every page has the right lang/dir (ar=rtl, en=ltr), viewport, title, one h1, links to its 3 pages, skip link, stylesheet link, aria-current; no http(s) URLs, no <script>; every relative href resolves to an existing file among all FILES (strip # and treat ../ paths from en/ and ar/); contact pages contain bracket placeholders; style.css has :focus-visible, prefers-reduced-motion and @media (min-width: 768px)."""

TASK = ff.TaskSpec("vet-site", IDEA, ("assets.py", "site_ar.py", "site_en.py", "test_site.py"), "test_site.py", None,
                   ("/usr/bin/python3", "-m", "unittest", "-v", "test_site"), BRIEF)
_BLOCK = re.compile(r"^=== FILE: ([A-Za-z0-9_./-]+) ===\n(.*?)\n=== END FILE ===[ \t]*$", re.S | re.M)


def to_json_reply(text):
    """Model replies with plain-text file blocks (avoids nested JSON escaping); the runtime expects {"files": {...}}."""
    files = {name: body.rstrip("\n") + "\n" for name, body in _BLOCK.findall(text)}
    return json.dumps({"files": files}, ensure_ascii=False) if files else text


def install():
    def wrapped_for(state, parts, task, approval_id):
        gen = _inner(state, parts, task, approval_id)

        def generate(contract):
            text = gen(contract)
            folder = save.OUT / contract["attempt_id"]
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "model-reply.txt").write_text(text, encoding="utf-8")
            return to_json_reply(text)

        return generate

    _inner = live.generator_for
    save._orig = wrapped_for  # the saver wraps this, so saved files come from the converted reply
    save.install()


ff.generic_task = lambda idea: TASK  # prepare/run (fullflow_live) build the task through this hook


def assemble(attempt_dir, out_dir):
    """Read the FILES literals from the saved modules (NO execution) and write the website tree."""
    out = Path(out_dir)
    for module in ("assets.py", "site_ar.py", "site_en.py"):
        tree = ast.parse((Path(attempt_dir) / module).read_text(encoding="utf-8"))
        assigns = [n for n in tree.body if isinstance(n, ast.Assign)]
        if len(tree.body) != 1 or len(assigns) != 1 or assigns[0].targets[0].id != "FILES":
            raise SystemExit(f"{module}: expected exactly one FILES assignment")
        for name, content in ast.literal_eval(assigns[0].value).items():
            target = (out / name).resolve()
            if out.resolve() not in target.parents:
                raise SystemExit(f"refusing path outside the site folder: {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
    (out / "index.html").write_text(
        '<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=ar/index.html">'
        '<title>Dr. Abrar</title></head><body><a href="ar/index.html">العربية</a> | <a href="en/index.html">English</a></body></html>',
        encoding="utf-8")


def main():
    install_script_guards()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "run"):
        s = sub.add_parser(name)
        s.add_argument("--pricing-sha256", required=True)
        s.add_argument("--owner-self-review", action="store_true", default=True)
        if name == "run":
            s.add_argument("--i-approve-one-live-call", action="store_true")
    s = sub.add_parser("assemble")
    s.add_argument("attempt_dir"); s.add_argument("out_dir")
    a = p.parse_args()
    if a.cmd == "assemble":
        return assemble(a.attempt_dir, a.out_dir)
    if a.cmd == "prepare":
        a.idea = IDEA
        live.cmd_prepare(a)
    else:
        install()  # converts the reply and saves what the model returned; only for the live run
        live.cmd_run(a)


if __name__ == "__main__":
    main()
