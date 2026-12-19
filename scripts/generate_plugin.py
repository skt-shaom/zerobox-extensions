#!/usr/bin/env python3
"""
Zerobox CloudStream3 Extension Auto-Generator
Fetches target site DOM + media/iframe URLs via Playwright + BeautifulSoup4,
and generates or auto-fixes a CloudStream3 Kotlin provider module via Gemini.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from google import genai
from playwright.sync_api import sync_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
MODEL_CANDIDATES = [
    os.environ.get("GEMINI_MODEL", "").strip(),
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
]
MODEL_NAME = next(m for m in MODEL_CANDIDATES if m)


def generate_with_fallback(client: genai.Client, prompt: str) -> str:
    """Call Gemini with automatic fallback across available flash models."""
    last_err: Exception | None = None
    for model in [m for m in MODEL_CANDIDATES if m]:
        try:
            response = client.models.generate_content(model=model, contents=prompt)
            return strip_markdown_fences(response.text or "")
        except Exception as exc:
            last_err = exc
            if "404" in str(exc) or "NOT_FOUND" in str(exc):
                print(f"[warn] Model {model} unavailable, trying next...", file=sys.stderr)
                continue
            raise
    raise RuntimeError(f"All Gemini models failed: {last_err}")


def sanitize_plugin_name(raw_name: str) -> str:
    """Convert an arbitrary plugin name into valid PascalCase identifier."""
    parts = re.findall(r"[A-Za-z0-9]+", raw_name or "")
    if not parts:
        raise ValueError("PLUGIN_NAME must contain at least one alphanumeric character.")
    pascal = "".join(p[0].upper() + p[1:] for p in parts)
    if pascal[0].isdigit():
        pascal = "Site" + pascal
    return pascal


def extract_clean_dom(html: str, max_chars: int = 18000) -> tuple[str, list[str]]:
    """Strip scripts/styles/noise and return compact HTML + discovered iframe URLs."""
    soup = BeautifulSoup(html, "html.parser")
    iframes: list[str] = []
    for frame in soup.find_all(["iframe", "video", "source"]):
        src = frame.get("src") or frame.get("data-src")
        if src and isinstance(src, str):
            iframes.append(src.strip())

    for tag in soup(["script", "style", "svg", "noscript", "meta", "link", "path"]):
        tag.decompose()

    # Keep only structural/selector-relevant attributes
    keep_attrs = {"id", "class", "href", "src", "data-src", "title", "alt", "action", "name", "type"}
    for el in soup.find_all(True):
        el.attrs = {k: v for k, v in el.attrs.items() if k in keep_attrs}

    cleaned = re.sub(r"\s+", " ", str(soup)).strip()
    return cleaned[:max_chars], list(dict.fromkeys(iframes))


def fetch_static_html(url: str, timeout_s: int = 12) -> str:
    """Fetch raw non-JS HTML to detect whether the site is an SPA shell."""
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                )
            },
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return resp.read().decode("utf-8", errors="replace")[:10000]
    except Exception:
        return ""


def inspect_url_with_playwright(url: str, timeout_ms: int = 30000) -> dict[str, Any]:
    """Load a URL in headless Chromium and capture DOM, XHR/fetch JSON APIs, iframes, and media URLs."""
    static_html = fetch_static_html(url)
    media_urls: list[str] = []
    iframe_urls: list[str] = []
    api_endpoints: list[dict[str, Any]] = []
    seen_api: set[str] = set()
    html = ""
    title = ""

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            )
        )
        page = context.new_page()

        def on_request(request) -> None:
            req_url = request.url
            lower = req_url.lower()
            if any(ext in lower for ext in (".m3u8", ".mp4", ".mpd", "embed", "player", "vidsrc", "vidlink", "stream")):
                if len(media_urls) < 40 and req_url not in media_urls:
                    media_urls.append(req_url)

        def on_response(response) -> None:
            try:
                req = response.request
                if req.resource_type not in ("xhr", "fetch"):
                    return
                res_url = response.url
                if res_url in seen_api or len(api_endpoints) >= 15:
                    return
                ct = (response.headers.get("content-type") or "").lower()
                if "json" not in ct and "/api" not in res_url.lower():
                    return
                seen_api.add(res_url)
                body_preview = ""
                try:
                    body_preview = response.text()[:1200]
                except Exception:
                    body_preview = ""
                api_endpoints.append({
                    "url": res_url,
                    "status": response.status,
                    "sample": body_preview,
                })
            except Exception:
                pass

        page.on("request", on_request)
        page.on("response", on_response)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(4500)
            html = page.content()
            title = page.title()
            for frame in page.frames:
                if frame.url and frame.url != "about:blank" and frame.url != url:
                    if frame.url not in iframe_urls:
                        iframe_urls.append(frame.url)
        except Exception as exc:
            print(f"[warn] Playwright fetch warning for {url}: {exc}", file=sys.stderr)
            try:
                html = page.content()
            except Exception:
                html = ""
        finally:
            browser.close()

    cleaned_dom, dom_iframes = extract_clean_dom(html)
    static_dom, _ = extract_clean_dom(static_html, max_chars=4000)
    all_iframes = list(dict.fromkeys(iframe_urls + dom_iframes))
    is_spa = len(static_dom) < 600 and len(cleaned_dom) > len(static_dom) * 2
    return {
        "url": url,
        "title": title,
        "is_spa_shell": is_spa,
        "static_html_excerpt": static_dom,
        "cleaned_dom": cleaned_dom,
        "api_endpoints": api_endpoints,
        "media_urls": media_urls[:25],
        "iframe_urls": all_iframes[:20],
    }


def strip_markdown_fences(text: str) -> str:
    """Remove ```kotlin / ``` fences if the model wrapped its response."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    return stripped.strip()


def next_plugin_version(build_gradle_path: Path) -> int:
    """Auto-Update Rule: increment existing version = N to N + 1, else 1."""
    if not build_gradle_path.exists():
        return 1
    content = build_gradle_path.read_text(encoding="utf-8")
    match = re.search(r"(?m)^\s*version\s*=\s*(\d+)\s*$", content)
    if match:
        return int(match.group(1)) + 1
    return 1


def write_plugin_gradle(plugin_dir: Path, plugin_name: str, site_url: str) -> int:
    build_gradle = plugin_dir / "build.gradle.kts"
    version = next_plugin_version(build_gradle)
    parsed = urlparse(site_url)
    domain = parsed.netloc or site_url
    icon_url = f"https://www.google.com/s2/favicons?domain={domain}&sz=%size%"

    gradle_content = f'''version = {version}

cloudstream {{
    language = "en"
    description = "Auto-generated Zerobox extension for {plugin_name} ({domain})"
    authors = listOf("Zerobox")
    status = 1
    tvTypes = listOf("Movie", "TvSeries")
    iconUrl = "{icon_url}"
}}
'''
    build_gradle.write_text(gradle_content, encoding="utf-8")
    return version


def write_plugin_entry(plugin_dir: Path, plugin_name: str, package_name: str) -> Path:
    src_dir = plugin_dir / "src" / "main" / "kotlin" / Path(*package_name.split("."))
    src_dir.mkdir(parents=True, exist_ok=True)
    plugin_kt = src_dir / f"{plugin_name}Plugin.kt"
    plugin_kt.write_text(
        f"""package {package_name}

import android.content.Context
import com.lagradost.cloudstream3.plugins.CloudstreamPlugin
import com.lagradost.cloudstream3.plugins.Plugin

@CloudstreamPlugin
class {plugin_name}Plugin : Plugin() {{
    override fun load(context: Context) {{
        registerMainAPI({plugin_name}Provider())
    }}
}}
""",
        encoding="utf-8",
    )
    return src_dir / f"{plugin_name}Provider.kt"


def ensure_included_in_settings(plugin_name: str) -> None:
    settings_path = ROOT_DIR / "settings.gradle.kts"
    content = settings_path.read_text(encoding="utf-8") if settings_path.exists() else ""
    include_line = f'include(":{plugin_name}")'
    if include_line not in content:
        if content and not content.endswith("\n"):
            content += "\n"
        content += f"{include_line}\n"
        settings_path.write_text(content, encoding="utf-8")


def generate_provider_code(
    client: genai.Client,
    plugin_name: str,
    package_name: str,
    site_url: str,
    site_info: dict[str, Any],
    sample_info: dict[str, Any] | None,
) -> str:
    base_url = f"{urlparse(site_url).scheme}://{urlparse(site_url).netloc}".rstrip("/")
    context_payload = {
        "plugin_name": plugin_name,
        "package_name": package_name,
        "main_url": base_url,
        "site_url": site_url,
        "site_title": site_info.get("title", ""),
        "is_spa_shell": site_info.get("is_spa_shell", False),
        "static_html_excerpt": site_info.get("static_html_excerpt", ""),
        "site_api_endpoints": site_info.get("api_endpoints", []),
        "site_iframes": site_info.get("iframe_urls", []),
        "site_media": site_info.get("media_urls", []),
        "site_dom_excerpt": site_info.get("cleaned_dom", ""),
    }
    if sample_info:
        context_payload["sample_video_url"] = sample_info.get("url", "")
        context_payload["sample_api_endpoints"] = sample_info.get("api_endpoints", [])
        context_payload["sample_iframes"] = sample_info.get("iframe_urls", [])
        context_payload["sample_media"] = sample_info.get("media_urls", [])
        context_payload["sample_dom_excerpt"] = sample_info.get("cleaned_dom", "")

    prompt = f"""You are an expert CloudStream3 Kotlin extension developer.
Generate a single, complete, compilable Kotlin file `{plugin_name}Provider.kt` for CloudStream3 (`com.lagradost:cloudstream3:pre-release`).

CRITICAL SPA / API RULE:
- CloudStream3 `app.get(url)` does NOT execute JavaScript!
- Inspect `is_spa_shell`, `static_html_excerpt`, `site_api_endpoints`, and `sample_api_endpoints`.
- If `static_html_excerpt` is an empty SPA shell (e.g. React/Vue/Next root div) and `site_api_endpoints` / `sample_api_endpoints` contain real JSON API endpoints (like TMDB, `/api/...`, etc.), DO NOT scrape `app.get(mainUrl).document` for HTML cards — instead call those real JSON API endpoints with `app.get(apiUrl).parsedSafe<MyDto>()` (preferred, no extra import needed) or `import com.lagradost.cloudstream3.utils.AppUtils.tryParseJson` / `import com.lagradost.cloudstream3.utils.AppUtils.parseJson` (with `@JsonProperty` data classes from `com.fasterxml.jackson.annotation.JsonProperty`). NEVER call bare `parseJson(...)` without importing `com.lagradost.cloudstream3.utils.AppUtils.parseJson`.
- For `loadLinks`, inspect `sample_iframes`, `sample_media`, and `sample_api_endpoints` to construct the real embed/stream URLs (and pass embed URLs to `loadExtractor(embedUrl, mainUrl, subtitleCallback, callback)` or direct `.m3u8`/`.mp4` URLs to `newExtractorLink(...)`).

REQUIREMENTS:
1. Package MUST be: `package {package_name}`
2. Class MUST be: `class {plugin_name}Provider : MainAPI()`
3. Set:
   - `override var mainUrl = "{base_url}"`
   - `override var name = "{plugin_name}"`
   - `override val hasMainPage = true`
   - `override var lang = "en"`
   - `override val supportedTypes = setOf(TvType.Movie, TvType.TvSeries)`
4. Implement:
   - `override val mainPage = mainPageOf(...)` (use real path(s) observed in the DOM, fallback to `"" to "Home"`)
   - `override suspend fun getMainPage(page: Int, request: MainPageRequest): HomePageResponse`
   - `override suspend fun search(query: String): List<SearchResponse>`
   - `override suspend fun load(url: String): LoadResponse`
   - `override suspend fun loadLinks(data: String, isCasting: Boolean, subtitleCallback: (SubtitleFile) -> Unit, callback: (ExtractorLink) -> Unit): Boolean`
5. Use ONLY standard CloudStream3 APIs that exist in `com.lagradost:cloudstream3:pre-release`:
   - `app.get(...)`, `.document` (Jsoup `Document`), `fixUrl(...)`, `fixUrlNull(...)`
   - `newHomePageResponse(...)`, `newMovieSearchResponse(...)`, `newTvSeriesSearchResponse(...)`, `newMovieLoadResponse(...)`, `newTvSeriesLoadResponse(...)`, `newEpisode(...)`
   - `loadExtractor(embedUrl, data, subtitleCallback, callback)` for iframe embeds
   - `newExtractorLink(source = name, name = name, url = streamUrl)` (from `com.lagradost.cloudstream3.utils.newExtractorLink`) or `M3u8Helper.generateM3u8(...)` for direct `.m3u8` / `.mp4` links.
6. Handle missing elements gracefully with safe calls (`?.`) and empty-list fallbacks so it never crashes on unexpected markup.
7. Output ONLY raw Kotlin code with NO markdown fences and NO prose explanation.

SITE INSPECTION DATA (JSON):
{json.dumps(context_payload, ensure_ascii=False)}
"""
    return generate_with_fallback(client, prompt)


def fix_provider_code(
    client: genai.Client,
    provider_path: Path,
    error_log_path: Path,
) -> str:
    current_code = provider_path.read_text(encoding="utf-8")
    error_log = error_log_path.read_text(encoding="utf-8", errors="replace")[-12000:]

    prompt = f"""You are an expert CloudStream3 Kotlin extension developer.
Fix all Gradle / Kotlin compilation errors in the following CloudStream3 provider file (`com.lagradost:cloudstream3:pre-release`).

RULES:
- Preserve the exact `package` declaration and class name.
- Fix any deprecated/missing imports (e.g., `import com.lagradost.cloudstream3.utils.AppUtils.parseJson`, `import com.lagradost.cloudstream3.utils.AppUtils.tryParseJson`, `import com.fasterxml.jackson.annotation.JsonProperty`, or use `app.get(url).parsedSafe<MyDto>()`), wrong method signatures, nullability errors, or incompatible `ExtractorLink` / `newExtractorLink` / `LoadResponse` calls.
- Output ONLY the full fixed Kotlin source file with NO markdown fences and NO commentary.

CURRENT KOTLIN FILE:
{current_code}

GRADLE ERROR LOG:
{error_log}
"""
    return generate_with_fallback(client, prompt)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate or auto-fix a CloudStream3 plugin.")
    parser.add_argument("--fix", type=str, default="", help="Path to Gradle error log for auto-fix mode.")
    args = parser.parse_args()

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("Error: GEMINI_API_KEY environment variable is required.", file=sys.stderr)
        return 1

    raw_name = os.environ.get("PLUGIN_NAME", "").strip()
    site_url = os.environ.get("SITE_URL", "").strip()
    sample_url = os.environ.get("SAMPLE_VIDEO_URL", "").strip()

    plugin_name = sanitize_plugin_name(raw_name)
    package_name = f"com.zerobox.extensions.{plugin_name.lower()}"
    plugin_dir = ROOT_DIR / plugin_name
    provider_path = (
        plugin_dir / "src" / "main" / "kotlin" / Path(*package_name.split(".")) / f"{plugin_name}Provider.kt"
    )

    client = genai.Client(api_key=api_key)

    if args.fix:
        error_log_path = Path(args.fix)
        if not provider_path.exists():
            print(f"Error: Provider file not found for --fix: {provider_path}", file=sys.stderr)
            return 1
        if not error_log_path.exists():
            print(f"Error: Error log not found: {error_log_path}", file=sys.stderr)
            return 1
        print(f"[fix] Auto-fixing {provider_path.name} using {MODEL_NAME}...")
        fixed_code = fix_provider_code(client, provider_path, error_log_path)
        provider_path.write_text(fixed_code + "\n", encoding="utf-8")
        print(f"[fix] Updated {provider_path}")
        return 0

    if not site_url:
        print("Error: SITE_URL environment variable is required.", file=sys.stderr)
        return 1

    print(f"[gen] Inspecting SITE_URL: {site_url}")
    site_info = inspect_url_with_playwright(site_url)
    sample_info = None
    if sample_url:
        print(f"[gen] Inspecting SAMPLE_VIDEO_URL: {sample_url}")
        sample_info = inspect_url_with_playwright(sample_url)

    plugin_dir.mkdir(parents=True, exist_ok=True)
    version = write_plugin_gradle(plugin_dir, plugin_name, site_url)
    provider_path = write_plugin_entry(plugin_dir, plugin_name, package_name)

    print(f"[gen] Generating {plugin_name}Provider.kt (v{version}) via {MODEL_NAME}...")
    provider_code = generate_provider_code(
        client=client,
        plugin_name=plugin_name,
        package_name=package_name,
        site_url=site_url,
        site_info=site_info,
        sample_info=sample_info,
    )
    provider_path.write_text(provider_code + "\n", encoding="utf-8")
    ensure_included_in_settings(plugin_name)

    print(f"[gen] Generated module :{plugin_name} (version = {version})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
