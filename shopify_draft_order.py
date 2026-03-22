#!/usr/bin/env python3
"""
Create a Shopify draft order with line item custom attributes.

Usage:
    python shopify_draft_order.py --variant-id gid://shopify/ProductVariant/123 \
        --attr "Farge=Himmelblå" --attr "Tastaturspråk=US"

    # Search for variant by product title:
    python shopify_draft_order.py --search "MacBook Air 13" \
        --attr "Farge=Himmelblå" --attr "Tastaturspråk=US"

    # List variants for a product:
    python shopify_draft_order.py --search "MacBook Air 13" --list-variants

Expects .env with:
    SHOPIFY_STORE_URL=https://your-store.myshopify.com
    SHOPIFY_ACCESS_TOKEN=shpat_xxxxx
"""

import os
import sys
import json
import argparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from dotenv import load_dotenv

load_dotenv()

STORE_URL = os.getenv("SHOPIFY_STORE_URL", "").rstrip("/")
ACCESS_TOKEN = os.getenv("SHOPIFY_ACCESS_TOKEN", "")
API_VERSION = os.getenv("SHOPIFY_API_VERSION", "2026-01")
GRAPHQL_URL = f"{STORE_URL}/admin/api/{API_VERSION}/graphql.json"


def graphql(query: str, variables: dict | None = None) -> dict:
    payload = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = Request(
        GRAPHQL_URL,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "X-Shopify-Access-Token": ACCESS_TOKEN,
        },
    )
    try:
        with urlopen(req) as resp:
            data = json.loads(resp.read())
    except HTTPError as e:
        body = e.read().decode()
        print(f"HTTP {e.code}: {body}", file=sys.stderr)
        sys.exit(1)

    if "errors" in data:
        for err in data["errors"]:
            print(f"  ⚠ {err.get('message', err)}", file=sys.stderr)
        sys.exit(1)
    return data["data"]


# ── Queries & Mutations ─────────────────────────────────────────────────────

SEARCH_PRODUCTS = """
query SearchProducts($query: String!) {
  products(first: 5, query: $query) {
    edges {
      node {
        id
        title
        variants(first: 30) {
          edges {
            node {
              id
              title
              sku
              price
              selectedOptions {
                name
                value
              }
            }
          }
        }
      }
    }
  }
}
"""

CREATE_DRAFT_ORDER = """
mutation DraftOrderCreate($input: DraftOrderInput!) {
  draftOrderCreate(input: $input) {
    draftOrder {
      id
      name
      invoiceUrl
      status
      lineItems(first: 10) {
        edges {
          node {
            title
            quantity
            customAttributes {
              key
              value
            }
            variant {
              id
              title
            }
          }
        }
      }
    }
    userErrors {
      field
      message
    }
  }
}
"""


def search_products(query: str) -> list[dict]:
    data = graphql(SEARCH_PRODUCTS, {"query": query})
    products = []
    for edge in data["products"]["edges"]:
        p = edge["node"]
        p["variants"] = [v["node"] for v in p["variants"]["edges"]]
        products.append(p)
    return products


def list_variants(query: str) -> None:
    products = search_products(query)
    if not products:
        print("No products found.")
        return

    for p in products:
        print(f"\n{p['title']}")
        print(f"  ID: {p['id']}")
        print(f"  Variants ({len(p['variants'])}):")
        for v in p["variants"]:
            opts = ", ".join(f"{o['name']}: {o['value']}" for o in v["selectedOptions"])
            print(f"    {v['id']}")
            print(f"      {v['title']} | SKU: {v.get('sku', '—')} | Price: {v['price']}")
            if opts:
                print(f"      Options: {opts}")


def create_draft_order(variant_id: str, attributes: list[dict],
                       quantity: int = 1, customer_email: str | None = None) -> None:
    line_item = {
        "variantId": variant_id,
        "quantity": quantity,
        "customAttributes": attributes,
    }

    draft_input: dict = {"lineItems": [line_item]}
    if customer_email:
        draft_input["email"] = customer_email

    print(f"\nCreating draft order...")
    print(f"  Variant: {variant_id}")
    print(f"  Quantity: {quantity}")
    print(f"  Attributes:")
    for attr in attributes:
        print(f"    {attr['key']}: {attr['value']}")

    data = graphql(CREATE_DRAFT_ORDER, {"input": draft_input})
    result = data["draftOrderCreate"]

    errors = result.get("userErrors", [])
    if errors:
        print("\n  ✗ Errors:")
        for err in errors:
            print(f"    {err['field']}: {err['message']}")
        return

    order = result["draftOrder"]
    print(f"\n  ✓ Draft order created!")
    print(f"    Name:       {order['name']}")
    print(f"    ID:         {order['id']}")
    print(f"    Status:     {order['status']}")
    print(f"    Invoice:    {order['invoiceUrl']}")

    for edge in order["lineItems"]["edges"]:
        li = edge["node"]
        print(f"\n    Line item: {li['title']}")
        if li.get("variant"):
            print(f"      Variant: {li['variant']['title']}")
        print(f"      Qty: {li['quantity']}")
        if li.get("customAttributes"):
            print(f"      Attributes:")
            for a in li["customAttributes"]:
                print(f"        {a['key']}: {a['value']}")


def main():
    parser = argparse.ArgumentParser(
        description="Create Shopify draft orders with line item attributes."
    )
    parser.add_argument("--variant-id", help="Product variant GID")
    parser.add_argument("--search", help="Search products by title")
    parser.add_argument("--list-variants", action="store_true",
                        help="List variants for search results (don't create order)")
    parser.add_argument("--attr", action="append", default=[],
                        help="Line item attribute as key=value (repeatable)")
    parser.add_argument("--qty", type=int, default=1, help="Quantity (default: 1)")
    parser.add_argument("--email", help="Customer email for the draft order")

    args = parser.parse_args()

    if not STORE_URL or not ACCESS_TOKEN:
        print("Error: Set SHOPIFY_STORE_URL and SHOPIFY_ACCESS_TOKEN in .env",
              file=sys.stderr)
        sys.exit(1)

    # List variants mode
    if args.list_variants:
        if not args.search:
            print("Error: --list-variants requires --search", file=sys.stderr)
            sys.exit(1)
        list_variants(args.search)
        return

    # Resolve variant ID
    variant_id = args.variant_id
    if not variant_id and args.search:
        products = search_products(args.search)
        if not products:
            print("No products found.", file=sys.stderr)
            sys.exit(1)
        if len(products) == 1 and len(products[0]["variants"]) == 1:
            variant_id = products[0]["variants"][0]["id"]
            print(f"Auto-selected: {products[0]['title']} — {products[0]['variants'][0]['title']}")
        else:
            print("Multiple matches found. Use --list-variants to pick one:")
            list_variants(args.search)
            return

    if not variant_id:
        print("Error: provide --variant-id or --search", file=sys.stderr)
        sys.exit(1)

    # Parse attributes
    attributes = []
    for a in args.attr:
        if "=" not in a:
            print(f"Error: attribute must be key=value, got: {a}", file=sys.stderr)
            sys.exit(1)
        key, value = a.split("=", 1)
        attributes.append({"key": key, "value": value})

    create_draft_order(variant_id, attributes, args.qty, args.email)


if __name__ == "__main__":
    main()
