"""
Municode-specific crawler handler.

Municode (library.municode.com) renders content via AngularJS with ui-router.
The left-nav sidebar contains nodeId links for every section of the ordinance code.

Strategy:
  1. Use Playwright ONCE to load the seed URL and extract:
     - productId  — from the <body> class attribute (e.g. "product_14867")
     - nodeIds    — from all ?nodeId= links in the left-nav sidebar
  2. Close Playwright — no more browser needed.
  3. For each nodeId, call the Municode DocActions API directly with httpx:
       POST https://library.municode.com/api/DocActions/saveAsDocx/{productId}
       Form data: fileName=<name>.docx, productId=<id>, nodeIds[]=<nodeId>
     Response JSON contains a blobUri pointing to an Azure-hosted .docx file.
  4. Download the .docx from the blobUri and save to S3.

Why this approach:
  - The API is unauthenticated (only analytics cookies, no session token).
  - productId is embedded in <body class="... product_14867 ..."> — extractable
    from static HTML before Angular bootstraps.
  - Bypasses all AngularJS rendering issues entirely.
  - One .docx per section, clean structured content for Bedrock KB ingestion.

Two scenarios based on the seed URL:
  Scenario A — no ?nodeId in seed URL:
    Discover all section nodeIds from the left-nav, then download each.
  Scenario B — ?nodeId present in seed URL:
    Download that single section directly (no discovery needed).
"""

import asyncio
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Dict, List, Optional
from urllib.parse import urlparse, parse_qs

import httpx

from .config import (
    ArtifactEntry, CrawlResult,
    STATUS_RUNNING, STATUS_COMPLETED, STATUS_FAILED,
    PHASE_DISCOVERING, PHASE_SCRAPING,
)
from .storage import StorageBackend


def is_municode_url(url: str) -> bool:
    """Return True if the URL is a Municode library page."""
    parsed = urlparse(url)
    return "library.municode.com" in parsed.netloc


class MunicodeHandler:
    """
    Downloads Municode section documents as .docx files via the DocActions API.
    Playwright is used only once for productId + nodeId discovery.
    All downloads are performed with httpx — no browser needed.
    """

    # Left-nav link selector
    _NAV_LINK_SELECTOR = "a[href*='nodeId=']"

    # Municode DocActions API endpoint (productId substituted at runtime)
    _DOCX_API_URL = "https://library.municode.com/api/DocActions/saveAsDocx/{product_id}"

    # Azure blob download timeout (seconds) — docx generation can take ~30s
    _BLOB_DOWNLOAD_TIMEOUT_S = 120

    # API POST timeout (seconds)
    _API_TIMEOUT_S = 60

    # Polite delay between API calls (seconds)
    _SECTION_DELAY_S = 2.0

    # httpx headers that mimic a browser — X-Csrf: 1 is required by the API
    _API_HEADERS = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": "https://library.municode.com",
        "X-Csrf": "1",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    }

    def __init__(
        self,
        seed_url: str,
        storage: StorageBackend,
        job_id: str,
        started_at: str,
        concurrency: int = 1,
    ):
        self.seed_url = seed_url
        self.storage = storage
        self.job_id = job_id
        self.started_at = started_at
        self.concurrency = max(1, concurrency)

        self._docx_results: List[CrawlResult] = []
        self._skipped: List[str] = []

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def run(self) -> Dict:
        """Run the Municode docx download pipeline. Returns a summary dict."""
        print("=" * 70)
        print("  MUNICODE HANDLER")
        print(f"  URL: {self.seed_url}")
        print("=" * 70)

        parsed = urlparse(self.seed_url)
        qs = parse_qs(parsed.query)
        seed_node_id = qs.get("nodeId", [None])[0]

        # --- Phase 1: Use Playwright to extract productId + nodeIds ---
        product_id, sections = await self._discover_with_playwright(seed_node_id)

        if not product_id:
            raise RuntimeError("Could not extract productId from Municode page body class")

        print(f"  productId: {product_id}")
        print(f"  Sections:  {len(sections)}")

        if not sections:
            print("  [MUNICODE] No sections found — nothing to download")
            return self._build_summary(0)

        self.storage.write_status(
            self.seed_url, STATUS_RUNNING, PHASE_SCRAPING,
            started_at=self.started_at,
            progress={"step": "municode_docx_download", "total": len(sections)},
        )

        print(f"\n[MUNICODE] Downloading {len(sections)} sections as .docx")
        print("-" * 40)

        # --- Phase 2: Download each section via httpx (no browser needed) ---
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(self._API_TIMEOUT_S),
            follow_redirects=True,
        ) as client:
            for i, section in enumerate(sections, 1):
                print(f"  [{i}/{len(sections)}] {section['name']}")
                try:
                    await self._download_section_docx(client, product_id, section)
                except Exception as e:
                    print(f"    ERROR: {e} — skipping")
                    self._skipped.append(section["url"])

                if i < len(sections):
                    await asyncio.sleep(self._SECTION_DELAY_S)

        return self._build_summary(len(sections))

    # ------------------------------------------------------------------
    # Phase 1: Playwright discovery
    # ------------------------------------------------------------------

    async def _discover_with_playwright(self, seed_node_id: Optional[str]):
        """
        Load the seed URL with Playwright, extract productId from <body> class,
        and collect all nodeId links from the left-nav.
        Returns (product_id, sections_list).
        """
        from playwright.async_api import async_playwright

        product_id: Optional[str] = None
        sections: List[Dict[str, str]] = []

        self.storage.write_status(
            self.seed_url, STATUS_RUNNING, PHASE_DISCOVERING,
            started_at=self.started_at,
            progress={"step": "municode_discovery"},
        )

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            page = await context.new_page()
            try:
                print(f"\n[MUNICODE] Loading seed URL for discovery...")
                await page.goto(self.seed_url, wait_until="networkidle", timeout=60_000)

                # Extract productId from <body class="... product_14867 ...">
                body_class = await page.evaluate("() => document.body.className")
                match = re.search(r'\bproduct_(\d+)\b', body_class or "")
                if match:
                    product_id = match.group(1)

                if seed_node_id:
                    # Scenario B: single section — no nav discovery needed
                    print(f"  Scenario B — single section (nodeId={seed_node_id})")
                    name = seed_node_id
                    sections = [{"url": self.seed_url, "name": name, "node_id": seed_node_id}]
                else:
                    # Scenario A: discover all sections from the left-nav
                    print(f"  Scenario A — discovering sections from left nav")
                    try:
                        await page.wait_for_selector(self._NAV_LINK_SELECTOR, timeout=15_000)
                    except Exception:
                        print("  [MUNICODE] Warning: nav links not found within timeout")

                    sections = await self._extract_nav_sections(page)

            except Exception as e:
                print(f"  [MUNICODE] Discovery error: {e}")
            finally:
                await page.close()
                await context.close()
                await browser.close()

        return product_id, sections

    async def _extract_nav_sections(self, page) -> List[Dict[str, str]]:
        """Extract all nodeId links from the left-nav of the loaded page."""
        links = await page.evaluate("""
            () => {
                const seen = new Set();
                const results = [];
                document.querySelectorAll('a[href]').forEach(a => {
                    const href = a.getAttribute('href') || '';
                    if (href.includes('nodeId=') && !seen.has(href)) {
                        seen.add(href);
                        results.push({
                            href: href,
                            text: (a.textContent || '').trim().replace(/\\s+/g, ' ')
                        });
                    }
                });
                return results;
            }
        """)

        base = f"{urlparse(self.seed_url).scheme}://{urlparse(self.seed_url).netloc}"
        base_path = urlparse(self.seed_url).path.rstrip("/")
        sections: List[Dict[str, str]] = []

        for link in links:
            href = link.get("href", "")
            text = link.get("text", "")

            if href.startswith("http"):
                full_url = href
            elif href.startswith("/"):
                full_url = base + href
            else:
                full_url = base + base_path + "/" + href.lstrip("./")

            qs = parse_qs(urlparse(full_url).query)
            node_id = qs.get("nodeId", [""])[0]
            if not node_id:
                continue

            name = text if text else node_id
            safe_name = re.sub(r'[^\w\s-]', '', name).strip()
            safe_name = re.sub(r'\s+', '_', safe_name)[:80] or node_id

            sections.append({"url": full_url, "name": safe_name, "node_id": node_id})

        return sections

    # ------------------------------------------------------------------
    # Phase 2: Download a single section as .docx via the API
    # ------------------------------------------------------------------

    async def _download_section_docx(
        self,
        client: httpx.AsyncClient,
        product_id: str,
        section: Dict[str, str],
    ):
        """
        POST to the Municode DocActions API to generate a .docx for this section,
        then download the resulting blob and save to S3.
        """
        node_id = section["node_id"]
        name = section["name"]
        url = section["url"]

        filename_base = re.sub(r'[^\w-]', '_', name)[:80]
        docx_filename = f"{filename_base}.docx"

        api_url = self._DOCX_API_URL.format(product_id=product_id)

        # POST to generate the docx — form-encoded, not JSON
        form_data = {
            "fileName": docx_filename,
            "productId": product_id,
            "nodeIds[]": node_id,
        }

        print(f"    POST {api_url} nodeIds[]={node_id}")
        resp = await client.post(
            api_url,
            data=form_data,
            headers={
                **self._API_HEADERS,
                "Referer": url,
            },
        )
        resp.raise_for_status()

        body = resp.json()
        blob_uri = body.get("BlobUri") or body.get("blobUri")
        if not blob_uri:
            raise RuntimeError(f"No blobUri in API response for {node_id}: {body}")

        print(f"    Blob URI: {blob_uri[:80]}...")

        # Download the .docx from Azure blob storage
        blob_resp = await client.get(
            blob_uri,
            timeout=httpx.Timeout(self._BLOB_DOWNLOAD_TIMEOUT_S),
        )
        blob_resp.raise_for_status()

        docx_bytes = blob_resp.content
        if len(docx_bytes) < 1000:
            raise RuntimeError(
                f"Downloaded .docx too small ({len(docx_bytes)} bytes) for {node_id}"
            )

        # Save .docx to S3 under kb-data-source
        stored = self.storage.save_data_bytes(
            "docs", f"{node_id}.docx", docx_bytes,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

        now = datetime.now(timezone.utc).isoformat()
        size_kb = len(docx_bytes) / 1024

        meta = {
            "source_url": url,
            "scope": "all",
            "content_type": "docx",
            "document_id": hashlib.md5(url.encode()).hexdigest(),
            "section_name": name,
            "node_id": node_id,
            "product_id": product_id,
            "blob_uri": blob_uri,
            "file_size_bytes": len(docx_bytes),
            "domain": urlparse(url).netloc,
            "crawled_at": now,
            "stored_path": stored,
        }
        self.storage.save_text(
            "all", "metadata",
            f"{node_id}.docx.metadata.json",
            json.dumps(meta, indent=2),
            content_type="application/json",
        )

        self.storage.record_artifact(ArtifactEntry(
            type="docx",
            source_url=url,
            s3_key=stored,
            size_bytes=len(docx_bytes),
        ))

        self._docx_results.append(CrawlResult(
            url=url,
            scope="all",
            title=name,
            word_count=0,
            char_count=len(docx_bytes),
            content_type="docx",
            file_path=stored,
            crawled_at=now,
            domain=urlparse(url).netloc,
        ))

        print(f"    Saved: {node_id}.docx ({size_kb:.1f} KB)")
        return stored

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------

    def _build_summary(self, total_sections: int) -> Dict:
        completed_at = datetime.now(timezone.utc).isoformat()
        start_dt = datetime.fromisoformat(self.started_at)
        end_dt = datetime.fromisoformat(completed_at)
        duration_seconds = int((end_dt - start_dt).total_seconds())

        summary = {
            "jobId": self.job_id,
            "source_url": self.seed_url,
            "handler": "municode",
            "timing": {
                "started_at": self.started_at,
                "completed_at": completed_at,
                "duration_seconds": duration_seconds,
                "duration_minutes": round(duration_seconds / 60, 1),
            },
            "sections": {
                "discovered": total_sections,
                "downloaded": len(self._docx_results),
                "skipped": len(self._skipped),
                "skipped_urls": self._skipped,
            },
            "totals": {
                "artifacts": len(self.storage._artifacts),
                "docx_files": len(self._docx_results),
            },
        }

        self.storage.save_text(
            "", "", "job_summary.json",
            json.dumps(summary, indent=2),
            content_type="application/json",
        )
        self.storage.write_manifest(self.seed_url)
        self.storage.write_status(
            self.seed_url, STATUS_COMPLETED, "MUNICODE_COMPLETE",
            started_at=self.started_at,
        )

        print("\n" + "=" * 70)
        print("  MUNICODE COMPLETE")
        print("=" * 70)
        print(f"  Sections:  {total_sections} discovered, {len(self._docx_results)} downloaded, {len(self._skipped)} skipped")
        print(f"  Artifacts: {len(self.storage._artifacts)}")
        print(f"  Duration:  {summary['timing']['duration_minutes']} minutes")
        print("=" * 70)

        return summary
