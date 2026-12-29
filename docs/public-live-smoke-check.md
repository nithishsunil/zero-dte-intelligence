# Verify the Public.com SPX live feed

This is a read-only connectivity check. It authenticates, lists SPX expirations,
fetches the nearest available expiration (today when listed), normalizes the
chain, and reports quote freshness. It does not submit orders.

## Local run

1. Create `auth.properties` in the repository root:

   ```properties
   [PUBLIC]
   PUBLIC_SECRET_KEY = "your-secret"
   PUBLIC_ACCOUNT_NUMBER = "your-account-number"
   ```

2. From the repository root, with the project environment active:

   ```bash
   pip install -e ".[dev]"
   python scripts/check_public.py
   ```

3. To test a specific expiration:

   ```bash
   python scripts/check_public.py --expiration YYYY-MM-DD
   ```

The command never prints credentials. A successful result confirms the API
connection and data normalization only; it does not establish that quotes are
exchange-real-time or that any strategy is profitable. If freshness is unknown,
the script says so rather than labelling the feed live.

## Common failures

- **Credentials not found:** check the exact `[PUBLIC]` section and property names.
- **401/authentication error:** verify the secret and that the API token can be issued.
- **403/permission error:** confirm the API key has `marketdata` scope and the account
  is entitled to SPX index options.
- **No expirations/contracts:** confirm the symbol and account's index-options access.
