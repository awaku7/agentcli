"""Regression checks for the self-hosted Web UI styles and fonts.

The served page used to load Tailwind from the Play CDN
(``cdn.tailwindcss.com``) and Inter / JetBrains Mono from Google Fonts.
``uagw`` is a loopback-only local app, so an offline machine (or a CDN
outage) rendered the UI unstyled.  Tailwind is now compiled at build
time into the shipped CSS bundle, the fonts are vendored woff2 files,
and the artifact preview's runtime Tailwind is the vendored Play CDN
script.  These checks pin that no external style/font reference comes
back and that the local replacements stay wired up.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_FORBIDDEN = (
    "cdn.tailwindcss.com",
    "fonts.googleapis.com",
    "fonts.gstatic.com",
)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _frontend_sources() -> list[Path]:
    base = ROOT / "frontend"
    paths = [base / "index.html"]
    for pattern in ("*.svelte", "*.js", "*.css"):
        paths.extend(sorted((base / "src").rglob(pattern)))
    return paths


def test_no_external_style_or_font_references() -> None:
    targets = [
        ROOT / "src/uagent/static/index.html",
        ROOT / "src/uagent/static/assets/index.js",
        ROOT / "src/uagent/static/assets/index.css",
        *_frontend_sources(),
    ]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for needle in _FORBIDDEN:
            assert needle not in text, f"{needle} referenced from {path}"


def test_tailwind_is_compiled_into_the_shipped_css() -> None:
    css = _read("src/uagent/static/assets/index.css")

    # A sample of utilities the components actually use, including
    # arbitrary values and a class-based dark variant.
    for needle in (
        ".flex{",
        ".hidden{",
        ".underline{",
        ".font-mono{",
        r".max-w-\[85\%\]",
        r".max-h-\[250px\]",
        r".text-\[10px\]",
        r".dark\:text-blue-400",
        r".md\:flex",
    ):
        assert needle in css, f"missing compiled utility {needle}"
    # The theme config moved from the inline tailwind.config block to
    # tailwind.config.js; the compiled font stacks carry its values.
    config = _read("frontend/tailwind.config.js")
    assert "darkMode: 'class'" in config
    assert "'JetBrains Mono'" in config
    assert "tailwind.config" not in _read("src/uagent/static/index.html")


def test_fonts_are_vendored_and_referenced_locally() -> None:
    for name in ("inter-latin.woff2", "jetbrains-mono-latin.woff2"):
        for rel in ("frontend/public/fonts", "src/uagent/static/fonts"):
            font = ROOT / rel / name
            assert font.is_file() and font.stat().st_size > 0, f"missing {font}"

    html = _read("src/uagent/static/index.html")
    assert "@font-face" in html
    assert "url('/static/fonts/inter-latin.woff2')" in html
    assert "url('/static/fonts/jetbrains-mono-latin.woff2')" in html


def test_generative_ui_prompt_does_not_reference_the_cdn() -> None:
    worker = _read("src/uagent/web_impl/agent_worker.py")

    # The Generative UI prompt used to tell the LLM to load Tailwind
    # from cdn.tailwindcss.com.  Artifact previews run through the
    # vendored Play runtime (see the preview test below), so the prompt
    # now tells the model to leave the script tag out entirely.
    assert "cdn.tailwindcss.com" not in worker
    assert "Do not include a Tailwind <script> tag" in worker
    assert "the preview environment supplies the Tailwind runtime" in worker


def test_locale_catalogs_do_not_carry_the_cdn_instruction() -> None:
    # The prompt is localized through gettext; no active catalog entry
    # (obsolete ``#~`` history lines excluded) may keep pointing the
    # model at the CDN host in any language.
    locales = ROOT / "src/uagent/locales"
    catalogs = [locales / "uagent.pot"]
    catalogs += sorted(locales.glob("*/LC_MESSAGES/uag.po"))
    assert len(catalogs) > 1
    for path in catalogs:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("#~"):
                continue
            assert "cdn.tailwindcss.com" not in line, f"{path}: {line}"


def test_artifact_preview_uses_the_vendored_tailwind_runtime() -> None:
    preview = _read("frontend/src/lib/components/PreviewPanel.svelte")
    bundle = _read("src/uagent/static/assets/index.js")

    # Artifact HTML carries arbitrary classes that a build-time scan of
    # the app sources cannot cover, so the preview keeps the runtime
    # compiler -- but served locally, not from the CDN.
    assert 'src="/static/tailwind-play.js"' in preview
    assert "/static/tailwind-play.js" in bundle
    for rel in ("frontend/public", "src/uagent/static"):
        script = ROOT / rel / "tailwind-play.js"
        assert script.is_file() and script.stat().st_size > 0, f"missing {script}"
