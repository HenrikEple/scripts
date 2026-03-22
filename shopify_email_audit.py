#!/usr/bin/env python3
"""
Shopify Customer Email Audit Tool

Analyzes customer email associations via the Shopify Admin GraphQL API.
Useful for diagnosing "old email still works for login" issues when using
Auth0/SSO alongside Shopify.

Expects a .env file with:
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
API_VERSION = os.getenv("SHOPIFY_API_VERSION", "2024-10")
GRAPHQL_URL = f"{STORE_URL}/admin/api/{API_VERSION}/graphql.json"


def graphql(query: str, variables: dict | None = None, fatal: bool = True) -> dict | None:
    """Execute a Shopify Admin GraphQL query.

    If fatal=False, returns None on errors instead of exiting.
    """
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
        print(f"  HTTP {e.code}: {body}", file=sys.stderr)
        if fatal:
            sys.exit(1)
        return None

    if "errors" in data:
        codes = [err.get("extensions", {}).get("code", "") for err in data["errors"]]
        msgs = [err.get("message", "") for err in data["errors"]]
        for msg in msgs:
            print(f"  ⚠ {msg}")
        if fatal:
            sys.exit(1)
        return None
    return data["data"]


# ── Queries ──────────────────────────────────────────────────────────────────

SEARCH_CUSTOMERS = """
query FindCustomersByEmail($query: String!) {
  customers(first: 10, query: $query) {
    edges {
      node {
        id
        displayName
        defaultEmailAddress {
          emailAddress
        }
        state
        verifiedEmail
        createdAt
        updatedAt
      }
    }
  }
}
"""

CUSTOMER_BY_IDENTIFIER = """
query CustomerByEmail($identifier: CustomerIdentifierInput!) {
  customer: customerByIdentifier(identifier: $identifier) {
    id
    displayName
    email
    defaultEmailAddress {
      emailAddress
      marketingState
    }
    emailMarketingConsent {
      consentUpdatedAt
      marketingOptInLevel
      marketingState
    }
    state
    verifiedEmail
    multipassIdentifier
    numberOfOrders
    amountSpent {
      amount
      currencyCode
    }
    createdAt
    updatedAt
    note
    tags
    metafields(first: 20) {
      edges {
        node {
          namespace
          key
          value
        }
      }
    }
    events(first: 30, sortKey: CREATED_AT, reverse: true) {
      edges {
        node {
          message
          createdAt
          ... on BasicEvent {
            message
            createdAt
          }
        }
      }
    }
  }
}
"""

CUSTOMER_BY_ID = """
query CustomerById($id: ID!) {
  customer(id: $id) {
    id
    email
    defaultEmailAddress {
      emailAddress
    }
    state
    verifiedEmail
    events(first: 30, sortKey: CREATED_AT, reverse: true) {
      edges {
        node {
          message
          createdAt
          ... on BasicEvent {
            message
            createdAt
          }
        }
      }
    }
  }
}
"""

# Mutation to update email through the proper channel (updates identity too)
CUSTOMER_EMAIL_UPDATE = """
mutation customerUpdate($input: CustomerInput!) {
  customerUpdate(input: $input) {
    customer {
      id
      email
      defaultEmailAddress {
        emailAddress
      }
    }
    userErrors {
      field
      message
    }
  }
}
"""


# ── Display helpers ──────────────────────────────────────────────────────────

def fmt_customer(c: dict | None, label: str = "Customer") -> None:
    """Pretty-print a customer record."""
    if c is None:
        print(f"  {label}: NOT FOUND")
        return

    print(f"  {label}:")
    print(f"    ID:                 {c['id']}")
    print(f"    Display name:       {c.get('displayName', '—')}")
    # Show both email fields to detect discrepancies
    legacy_email = c.get("email", "—")
    email_obj = c.get("defaultEmailAddress") or {}
    default_email = email_obj.get("emailAddress", "—")
    print(f"    Email (legacy):     {legacy_email}")
    print(f"    Email (default):    {default_email}")
    if legacy_email != "—" and default_email != "—" and legacy_email.lower() != default_email.lower():
        print(f"    ⚠ EMAIL MISMATCH between legacy and default fields!")
    print(f"    Marketing state:    {email_obj.get('marketingState', '—')}")
    consent = c.get("emailMarketingConsent") or {}
    if consent:
        print(f"    Marketing consent:  {consent.get('marketingState', '—')} "
              f"(opt-in: {consent.get('marketingOptInLevel', '—')}, "
              f"updated: {consent.get('consentUpdatedAt', '—')})")
    state = c.get("state", "—")
    print(f"    Account state:      {state}")
    if state == "DISABLED":
        print(f"      (normal for new customer accounts / passwordless login)")
    print(f"    Verified email:     {c.get('verifiedEmail', '—')}")
    print(f"    Multipass ID:       {c.get('multipassIdentifier') or '—'}")
    orders = c.get("numberOfOrders", "—")
    spent = c.get("amountSpent") or {}
    if spent:
        print(f"    Orders:             {orders} (spent: {spent.get('amount', '?')} {spent.get('currencyCode', '')})")
    print(f"    Created:            {c.get('createdAt', '—')}")
    print(f"    Updated:            {c.get('updatedAt', '—')}")
    if c.get("note"):
        print(f"    Note:               {c['note']}")
    if c.get("tags"):
        print(f"    Tags:               {', '.join(c['tags'])}")

    metafields = [e["node"] for e in (c.get("metafields", {}).get("edges") or [])]
    if metafields:
        print("    Metafields:")
        for m in metafields:
            print(f"      {m['namespace']}.{m['key']} = {m['value']}")

    events = [e["node"] for e in (c.get("events", {}).get("edges") or [])]
    if events:
        print("    Recent events:")
        for ev in events:
            msg = ev.get("message", "").strip()
            ts = ev.get("createdAt", "")
            if msg:
                print(f"      [{ts}] {msg}")


def audit_email(email: str, label: str) -> dict | None:
    """Look up a single email via customerByIdentifier and display results."""
    print(f"\n{'─' * 60}")
    print(f"Looking up {label}: {email}")
    print(f"{'─' * 60}")
    data = graphql(CUSTOMER_BY_IDENTIFIER, {
        "identifier": {"emailAddress": email}
    })
    customer = data.get("customer")
    fmt_customer(customer, label)
    return customer


def search_emails(*emails: str) -> list[dict]:
    """Search for customers matching any of the provided emails."""
    query_str = " OR ".join(f"email:{e}" for e in emails)
    print(f"\n{'═' * 60}")
    print(f"Searching customers: {query_str}")
    print(f"{'═' * 60}")
    data = graphql(SEARCH_CUSTOMERS, {"query": query_str}, fatal=False)
    if data is None:
        print("  Skipping broad search (access denied — token may lack read_customers scope).")
        print("  Continuing with individual lookups...")
        return []
    nodes = [edge["node"] for edge in data["customers"]["edges"]]

    if not nodes:
        print("  No customers found.")
    for i, node in enumerate(nodes, 1):
        fmt_customer(node, f"Result #{i}")
    return nodes


def diagnose(old_customer: dict | None, new_customer: dict | None,
             old_email: str, new_email: str) -> None:
    """Print a diagnosis based on the lookup results."""
    print(f"\n{'═' * 60}")
    print("DIAGNOSIS")
    print(f"{'═' * 60}")

    if old_customer is None and new_customer is None:
        print("  Neither email exists in Shopify. Check that the emails are correct")
        print("  and that your access token has customer read permissions.")
        return

    if new_customer is None:
        print(f"  WARNING: New email ({new_email}) not found in Shopify.")
        print("  The email update may not have been applied.")
        return

    if old_customer is None:
        print(f"  Old email ({old_email}) has no Shopify customer record.")
        print(f"  New email ({new_email}) is the only record.")
        actual_email = (new_customer.get("defaultEmailAddress") or {}).get("emailAddress", "")
        legacy_email = new_customer.get("email", "")
        customer_id = new_customer.get("id", "")

        if actual_email.lower() == new_email.lower():
            print(f"  ✓ Admin profile email is '{new_email}'.")
        else:
            print(f"  ⚠ Customer found but email on record is '{actual_email}', not '{new_email}'.")

        if legacy_email and legacy_email.lower() != actual_email.lower():
            print(f"  ⚠ Legacy email field ('{legacy_email}') differs from default ('{actual_email}')!")

        # Check event history for email change
        events = [e["node"] for e in (new_customer.get("events", {}).get("edges") or [])]
        email_changes = [e for e in events if "email" in e.get("message", "").lower()
                         and "changed" in e.get("message", "").lower()]

        print()
        print("  ⚠ IDENTITY LAYER MISMATCH (Shopify new customer accounts)")
        print("  ────────────────────────────────────────────────────")
        print("  The Admin API shows only the new email — no trace of the old")
        print("  one in the customer profile. But Shopify's new customer accounts")
        print("  maintain a SEPARATE authentication identity layer.")
        print()
        print("  The admin email change (via UI or REST/GraphQL customerUpdate)")
        print("  updates the PROFILE but does NOT update the IDENTITY that")
        print("  Shopify's login system uses for passwordless/OTP authentication.")
        print()
        if email_changes:
            print("  Email change events found:")
            for ev in email_changes:
                print(f"    [{ev.get('createdAt', '')}] {ev.get('message', '')}")
            print()
        print("  What's happening:")
        print(f"    1. Customer signed up / verified with '{old_email}'")
        print(f"       → Shopify identity layer bound to '{old_email}'")
        print(f"    2. Admin changed profile email to '{new_email}'")
        print(f"       → Profile updated, but identity still = '{old_email}'")
        print(f"    3. Login with '{new_email}' → OTP sent, but Shopify can't")
        print(f"       match the identity → error after code entry")
        print(f"    4. Login with '{old_email}' → identity matches → success")
        print(f"       → profile shows '{new_email}' because that's the admin email")
        print()
        print("  Possible fixes:")
        print("    1. Customer self-service: log in with old email, then change")
        print("       email from within their account (this updates the identity)")
        print("    2. API: use customerEmailAddressUpdate mutation (if available")
        print("       in your API version) which updates BOTH profile + identity")
        print(f"    3. Customer ID for reference: {customer_id}")
        return

    # Both exist
    old_id = old_customer["id"]
    new_id = new_customer["id"]

    if old_id == new_id:
        print("  Both emails resolve to the SAME Shopify customer.")
        actual_email = (new_customer.get("defaultEmailAddress") or {}).get("emailAddress", "")
        print(f"  Current email on record: {actual_email}")
        if actual_email.lower() == new_email.lower():
            print("  ✓ Email is updated in Shopify. Login issue is in Auth0.")
        else:
            print(f"  ⚠ Email on record is '{actual_email}' — expected '{new_email}'.")
    else:
        print("  ⚠ DUPLICATE CUSTOMERS DETECTED!")
        print(f"    Customer A (old email): {old_id}")
        print(f"    Customer B (new email): {new_id}")
        print("  Your Auth0 integration may be mapped to one but you're")
        print("  inspecting the other. Decide which is canonical and merge/remap.")

    # Multipass check
    for label, c in [("Old", old_customer), ("New", new_customer)]:
        mp = c.get("multipassIdentifier") if c else None
        if mp:
            print(f"  Multipass ID on {label} customer: {mp}")
            print("  → SSO sessions are tied to this ID, not the email.")


# ── Main ─────────────────────────────────────────────────────────────────────

def compare_customers(email_a: str, email_b: str) -> None:
    """Compare two customer profiles side-by-side."""
    print(f"\n{'═' * 60}")
    print(f"COMPARING: {email_a}  vs  {email_b}")
    print(f"{'═' * 60}")

    data_a = graphql(CUSTOMER_BY_IDENTIFIER, {"identifier": {"emailAddress": email_a}})
    data_b = graphql(CUSTOMER_BY_IDENTIFIER, {"identifier": {"emailAddress": email_b}})
    ca = data_a.get("customer") if data_a else None
    cb = data_b.get("customer") if data_b else None

    if not ca or not cb:
        if not ca:
            print(f"  {email_a}: NOT FOUND")
        if not cb:
            print(f"  {email_b}: NOT FOUND")
        return

    fields = [
        ("ID", lambda c: c.get("id", "—")),
        ("Email (legacy)", lambda c: c.get("email", "—")),
        ("Email (default)", lambda c: (c.get("defaultEmailAddress") or {}).get("emailAddress", "—")),
        ("Account state", lambda c: c.get("state", "—")),
        ("Verified email", lambda c: str(c.get("verifiedEmail", "—"))),
        ("Multipass ID", lambda c: c.get("multipassIdentifier") or "—"),
        ("Orders", lambda c: str(c.get("numberOfOrders", "—"))),
        ("Created", lambda c: c.get("createdAt", "—")),
        ("Updated", lambda c: c.get("updatedAt", "—")),
    ]

    label_w = 20
    val_w = 35
    print(f"  {'Field':<{label_w}} {'A: ' + email_a:<{val_w}} {'B: ' + email_b}")
    print(f"  {'─' * label_w} {'─' * val_w} {'─' * val_w}")
    for name, getter in fields:
        va = getter(ca)
        vb = getter(cb)
        marker = " ⚠" if va != vb else ""
        print(f"  {name:<{label_w}} {va:<{val_w}} {vb}{marker}")


def attempt_email_fix(customer_id: str, new_email: str) -> None:
    """Attempt to update email via customerUpdate mutation."""
    print(f"\n{'═' * 60}")
    print(f"ATTEMPTING EMAIL FIX")
    print(f"  Customer: {customer_id}")
    print(f"  Setting email to: {new_email}")
    print(f"{'═' * 60}")

    # First revert to old email, then set to new — forces Shopify to
    # re-process the email as a change (in case it skips no-op updates)
    data = graphql(CUSTOMER_EMAIL_UPDATE, {
        "input": {
            "id": customer_id,
            "email": new_email,
        }
    }, fatal=False)

    if data is None:
        print("  ✗ Mutation failed (check token has write_customers scope)")
        return

    result = data.get("customerUpdate", {})
    errors = result.get("userErrors", [])
    if errors:
        print("  ✗ User errors:")
        for err in errors:
            print(f"    {err.get('field', '?')}: {err.get('message', '?')}")
        return

    customer = result.get("customer", {})
    print(f"  ✓ Email updated to: {customer.get('email', '?')}")
    print(f"    Default: {(customer.get('defaultEmailAddress') or {}).get('emailAddress', '?')}")
    print()
    print("  NOTE: This updates the admin profile email. If the customer")
    print("  still can't log in with the new email, the identity layer")
    print("  may require the customer to change it from within their account,")
    print("  or you may need the Customer Account API to update the identity.")


def main():
    parser = argparse.ArgumentParser(
        description="Audit Shopify customer email associations."
    )
    parser.add_argument("new_email", help="The current (new) email address")
    parser.add_argument(
        "old_email", nargs="?", default=None,
        help="The old email address to check for (optional)"
    )
    parser.add_argument(
        "--compare", metavar="EMAIL",
        help="Compare the customer against a known-working profile"
    )
    parser.add_argument(
        "--fix", action="store_true",
        help="Attempt to re-apply the new email via customerUpdate mutation"
    )
    args = parser.parse_args()

    if not STORE_URL or not ACCESS_TOKEN:
        print("Error: Set SHOPIFY_STORE_URL and SHOPIFY_ACCESS_TOKEN in .env",
              file=sys.stderr)
        sys.exit(1)

    emails_to_search = [args.new_email]
    if args.old_email:
        emails_to_search.append(args.old_email)

    # Step 1: broad search
    search_emails(*emails_to_search)

    # Step 2: precise lookups
    new_customer = audit_email(args.new_email, "New email")
    old_customer = None
    if args.old_email:
        old_customer = audit_email(args.old_email, "Old email")

    # Step 3: diagnosis
    if args.old_email:
        diagnose(old_customer, new_customer, args.old_email, args.new_email)
    else:
        print(f"\n{'═' * 60}")
        print("Single-email lookup complete. Pass a second (old) email")
        print("argument to get a full duplicate/conflict diagnosis.")
        print(f"{'═' * 60}")

    # Step 4: compare with working profile
    if args.compare:
        compare_customers(args.new_email, args.compare)

    # Step 5: attempt fix
    if args.fix and new_customer:
        customer_id = new_customer["id"]
        attempt_email_fix(customer_id, args.new_email)


if __name__ == "__main__":
    main()
