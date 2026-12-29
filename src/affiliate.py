from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .config import CONFIG_DIR, Settings

SHOPEE_VN_GRAPHQL_URL = "https://open-api.affiliate.shopee.vn/graphql"


@dataclass
class AffiliateMatch:
    product_name: str
    affiliate_url: str
    comment_text: str


def match_local_product(
    keywords: list[str],
    caption: str,
    products_path: Path | None = None,
) -> AffiliateMatch | None:
    path = products_path or (CONFIG_DIR / "products.json")
    if not path.exists():
        return None

    with path.open("r", encoding="utf-8") as f:
        products: list[dict[str, Any]] = json.load(f)

    haystack = (" ".join(keywords) + " " + caption).lower()
    best_product: dict[str, Any] | None = None
    best_score = 0

    for prod in products:
        score = sum(1 for kw in prod.get("keywords", []) if kw.lower() in haystack)
        if score > best_score:
            best_score = score
            best_product = prod

    if not best_product or best_score == 0:
        return None

    url = best_product["affiliate_url"]
    hook = best_product.get("comment_hook", "Tham khảo sản phẩm liên quan tại đây:")
    return AffiliateMatch(
        product_name=best_product["name"],
        affiliate_url=url,
        comment_text=f"{hook}\n{url}",
    )


def _shopee_auth_header(app_id: str, secret: str, payload: str, timestamp: int | None = None) -> str:
    ts = int(timestamp if timestamp is not None else time.time())
    sig_raw = f"{app_id}{ts}{payload}{secret}".encode("utf-8")
    signature = hashlib.sha256(sig_raw).hexdigest()
    return f"SHA256 Credential={app_id}, Timestamp={ts}, Signature={signature}"


def fetch_shopee_api_product(
    keywords: list[str],
    settings: Settings,
) -> AffiliateMatch | None:
    """Queries Shopee Affiliate VN Open API (productOfferV2) for a matching product."""
    if not settings.shopee_app_id or not settings.shopee_secret or not keywords:
        return None

    keyword = keywords[0]
    query = """
    query ($keyword: String!) {
      productOfferV2(keyword: $keyword, sortType: 2, page: 1, limit: 5) {
        nodes {
          productName
          offerLink
          ratingStar
          soldCount
          commissionRate
        }
      }
    }
    """
    payload = json.dumps({"query": query, "variables": {"keyword": keyword}}, separators=(",", ":"))
    headers = {
        "Content-Type": "application/json",
        "Authorization": _shopee_auth_header(settings.shopee_app_id, settings.shopee_secret, payload),
    }

    resp = httpx.post(SHOPEE_VN_GRAPHQL_URL, content=payload, headers=headers, timeout=15.0)
    resp.raise_for_status()
    nodes = resp.json().get("data", {}).get("productOfferV2", {}).get("nodes", [])
    if not nodes:
        return None

    # Prefer well-rated, high-selling items
    nodes.sort(
        key=lambda n: (float(n.get("ratingStar") or 0), int(n.get("soldCount") or 0)),
        reverse=True,
    )
    top = nodes[0]
    url = top.get("offerLink")
    if not url:
        return None

    name = top.get("productName", keyword)
    return AffiliateMatch(
        product_name=name,
        affiliate_url=url,
        comment_text=f"Anh em quan tâm {name} có thể tham khảo link Shopee chính hãng tại đây:\n{url}",
    )


def build_affiliate_comment(
    *,
    keywords: list[str],
    caption: str,
    settings: Settings,
    products_path: Path | None = None,
) -> AffiliateMatch | None:
    if not settings.enable_affiliate:
        return None

    if settings.shopee_affiliate_mode == "api":
        match = fetch_shopee_api_product(keywords, settings)
        if match:
            return match

    return match_local_product(keywords, caption, products_path=products_path)
