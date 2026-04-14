"""
KCMO Information Bulletin handler.

kcmo.gov serves PDFs via URLs like:
  https://www.kcmo.gov/home/showpublisheddocument/16052/639020782232700000

These have no .pdf extension but return Content-Type: application/pdf.
The IB index page is JS-rendered (CivicPlus CMS) and blocks plain HTTP clients.

Strategy:
  1. Use Playwright ONCE to render the IB index page and extract all
     showpublisheddocument hrefs from the table.
  2. Close Playwright — no more browser needed.
  3. Download each PDF via httpx with browser-like headers (no WAF on downloads).
  4. Save to storage with metadata.
"""

import asyncio
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from .config import (
    ArtifactEntry, CrawlResult,
    STATUS_RUNNING, STATUS_COMPLETED, STATUS_FAILED,
    PHASE_DISCOVERING, PHASE_SCRAPING,
    BACKOFF_BASE, BACKOFF_MAX, MAX_RETRIES,
)
from .storage import StorageBackend


def is_kcmo_ib_url(url: str) -> bool:
    """Return True if the URL is a KCMO Information Bulletin index page."""
    parsed = urlparse(url)
    return (
        "kcmo.gov" in parsed.netloc
        and "information-bulletin" in parsed.path.lower()
    )


class KcmoIbHandler:
    """
    Downloads KCMO Information Bulletin PDFs.
    Playwright renders the JS page once to extract links; httpx downloads the PDFs.
    """

    _DL_HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/pdf,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.kcmo.gov/",
    }

    def __init__(
        self,
        seed_url: str,
        storage: StorageBackend,
        job_id: str,
        started_at: str,
        concurrency: int = 5,
    ):
        self.seed_url = seed_url
        self.storage = storage
        self.job_id = job_id
        self.started_at = started_at
        self.concurrency = max(1, concurrency)
        self._pdf_results: List[CrawlResult] = []

    async def run(self) -> Dict:
        """Run the IB PDF download pipeline. Returns a summary dict."""
        print("=" * 70)
        print("  KCMO IB HANDLER")
        print(f"  URL: {self.seed_url}")
        print("=" * 70)

        self.storage.write_status(
            self.seed_url, STATUS_RUNNING, PHASE_DISCOVERING,
            started_at=self.started_at,
        )

        # Phase 1: Playwright renders the page, extract showpublisheddocument URLs
        print(f"\n[PHASE 1] Discovering IB PDF links via Playwright...")
        print("-" * 40)
        pdf_urls = await self._discover_pdf_links()
        print(f"  Found {len(pdf_urls)} PDF links")

        if not pdf_urls:
            print("  No PDF links found — check if page structure changed")
            return self._build_summary(0)

        # Phase 2: Download all PDFs via httpx
        print(f"\n[PHASE 2] Downloading {len(pdf_urls)} PDFs...")
        print("-" * 40)
        self.storage.write_status(
            self.seed_url, STATUS_RUNNING, PHASE_SCRAPING,
            started_at=self.started_at,
        )
        await self._download_all(pdf_urls)

        return self._build_summary(len(pdf_urls))

    async def _discover_pdf_links(self) -> List[str]:
        """Fetch the IB index page and extract PDF hrefs.

        kcmo.gov is behind Akamai WAF which blocks headless browsers by TLS
        fingerprint. curl_cffi impersonates Chrome's TLS handshake at the
        socket level — no browser process needed, just an HTTP request that
        looks exactly like Chrome to the WAF.
        """
        import asyncio
        from curl_cffi.requests import AsyncSession
        from bs4 import BeautifulSoup

        headers = {
            "User-Agent": self._DL_HEADERS["User-Agent"],
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
        }

        pdf_urls: List[str] = []
        print(f"  Fetching {self.seed_url} with Chrome TLS impersonation...")

        try:
            async with AsyncSession(impersonate="chrome124") as session:
                resp = await session.get(
                    self.seed_url,
                    headers=headers,
                    timeout=30,
                    allow_redirects=True,
                )
                print(f"  HTTP {resp.status_code} ({len(resp.content)} bytes)")

                if resp.status_code != 200:
                    print(f"  [ERROR] Unexpected status {resp.status_code}")
                    print(f"  [DEBUG] Response snippet: {resp.text[:300]}")
                    return []

                html = resp.text
                if "access denied" in html.lower()[:500]:
                    print(f"  [ERROR] WAF block still present in response body")
                    print(f"  [DEBUG] HTML snippet: {html[:500]}")
                    return []

                # Parse with BeautifulSoup — find all showpublisheddocument hrefs
                soup = BeautifulSoup(html, "html.parser")
                seen: dict = {}
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    if "showpublisheddocument" in href:
                        # Normalise to absolute URL
                        if href.startswith("/"):
                            href = f"https://www.kcmo.gov{href}"
                        if href not in seen:
                            seen[href] = True
                            pdf_urls.append(href)

                print(f"  Extracted {len(pdf_urls)} showpublisheddocument links")
                for u in pdf_urls[:3]:
                    print(f"    {u[:80]}")
                if len(pdf_urls) > 3:
                    print(f"    ... and {len(pdf_urls) - 3} more")

                if not pdf_urls:
                    print(f"  [DEBUG] HTML snippet (first 1000 chars):")
                    print(f"  {html[:1000]}")

        except Exception as e:
            print(f"  [ERROR] curl_cffi fetch failed: {e}")

        return pdf_urls

    async def _download_all(self, pdf_urls: List[str]) -> None:
        """Download all PDFs concurrently using curl_cffi (Chrome TLS impersonation)."""
        from curl_cffi.requests import AsyncSession

        sem = asyncio.Semaphore(self.concurrency)
        # Single shared session — reuses the TLS connection pool
        async with AsyncSession(impersonate="chrome124") as session:
            tasks = [self._download_one(url, sem, session) for url in pdf_urls]
            await asyncio.gather(*tasks, return_exceptions=True)
        print(f"\n  Downloaded {len(self._pdf_results)}/{len(pdf_urls)} PDFs")

    async def _download_one(self, url: str, sem: asyncio.Semaphore, session) -> None:
        """Download a single PDF with retry using the shared curl_cffi session."""
        import random

        dl_headers = {
            **self._DL_HEADERS,
            "Accept": "application/pdf,*/*;q=0.8",
            "Referer": self.seed_url,
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "same-origin",
        }

        async with sem:
            for attempt in range(MAX_RETRIES):
                try:
                    r = await session.get(url, headers=dl_headers, timeout=60, allow_redirects=True)
                    if r.status_code == 200:
                        data = r.content
                        ct = r.headers.get("content-type", "")
                        # Verify it's actually a PDF
                        if "pdf" not in ct.lower() and not data.startswith(b"%PDF"):
                            print(f"  SKIP (not PDF, ct={ct[:40]}) {url[:70]}")
                            return
                        await self._save_pdf(url, data)
                        return
                    elif r.status_code in (429, 503) and attempt < MAX_RETRIES - 1:
                        wait = min(BACKOFF_BASE ** (attempt + 1) + random.uniform(0, 1), BACKOFF_MAX)
                        print(f"  [{r.status_code}] retry in {wait:.1f}s: {url[:60]}")
                        await asyncio.sleep(wait)
                    else:
                        print(f"  SKIP (HTTP {r.status_code}) {url[:70]}")
                        return
                except Exception as e:
                    if attempt < MAX_RETRIES - 1:
                        await asyncio.sleep(BACKOFF_BASE ** attempt)
                    else:
                        print(f"  ERROR {url[:60]}: {e}")

    async def _save_pdf(self, url: str, data: bytes) -> None:
        """Save PDF bytes to storage with metadata."""
        pdf_id = hashlib.md5(url.encode()).hexdigest()
        # Extract doc ID from URL: /home/showpublisheddocument/<doc_id>[/<timestamp>]
        parts = urlparse(url).path.strip("/").split("/")
        # Find the segment after "showpublisheddocument"
        try:
            idx = parts.index("showpublisheddocument")
            doc_id_part = parts[idx + 1] if idx + 1 < len(parts) else pdf_id
        except ValueError:
            doc_id_part = pdf_id
        filename = f"ib_{doc_id_part}.pdf"

        stored = self.storage.save_data_bytes("pdfs", filename, data, content_type="application/pdf")

        now = datetime.now(timezone.utc).isoformat()
        meta = {
            "source_url": url,
            "scope": "all",
            "content_type": "pdf",
            "document_id": pdf_id,
            "file_size_bytes": len(data),
            "domain": urlparse(url).netloc,
            "crawled_at": now,
            "stored_path": stored,
        }
        self.storage.save_text(
            "pdfs", "metadata", f"{filename}.metadata.json",
            json.dumps(meta, indent=2), content_type="application/json",
        )
        self.storage.record_artifact(ArtifactEntry(
            type="pdf", source_url=url, s3_key=stored, size_bytes=len(data),
        ))
        size_mb = len(data) / (1024 * 1024)
        self._pdf_results.append(CrawlResult(
            url=url, scope="all", title=filename,
            word_count=0, char_count=len(data), content_type="pdf",
            file_path=stored, crawled_at=now, domain=urlparse(url).netloc,
        ))
        print(f"  [PDF] {filename} ({size_mb:.2f} MB)")

    def _build_summary(self, total_discovered: int) -> Dict:
        now = datetime.now(timezone.utc).isoformat()
        summary = {
            "job_id": self.job_id,
            "source_url": self.seed_url,
            "handler": "kcmo_ib",
            "pdfs_discovered": total_discovered,
            "pdfs_downloaded": len(self._pdf_results),
            "completed_at": now,
        }
        self.storage.write_status(
            self.seed_url, STATUS_COMPLETED, "COMPLETE",
            started_at=self.started_at,
        )
        print("\n" + "=" * 70)
        print(f"  KCMO IB COMPLETE: {len(self._pdf_results)}/{total_discovered} PDFs downloaded")
        print("=" * 70)
        return summary
