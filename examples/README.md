# autolangchat Examples

This directory contains examples showing how to integrate `autolangchat` with different web frameworks.

## Directory Structure

- **`expressjs/`** - Complete Express.js integration example with working server
- **`fastAPI/`** - FastAPI integration examples
- **`sso_okta_example.py`** - SSO authentication with Okta (OAuth2 Authorization Code + PKCE)
- **`sso_azure_ad_example.py`** - SSO authentication with Microsoft Entra ID (Azure AD)

> **Chat UI note:** The `fastAPI/` and `sso_*` examples below mount the autolangchat plugin,
> but the chat UI itself is a separate React/Vite app — it is not served by the FastAPI
> backend in development. After starting any of these example scripts, also run
> `cd frontend && npm run dev` in another shell (dev server defaults to port 3000) and open
> `http://localhost:3000/chat/ui/`. See [`fastAPI/README.md`](fastAPI/README.md#frontend-dev-server-required-for-the-chat-ui)
> and [`frontend/README.md`](../frontend/README.md) for details.

## Quick Start Guide

### Express.js Integration (Recommended for Learning)

The Express.js example provides the most comprehensive demonstration of framework-agnostic capabilities.

```bash
# 1. Set up Express.js server
cd examples/expressjs/
npm install
npm start  # Starts server on port 3000

# 2. In another terminal, test Python integration
cd examples/expressjs/
poetry run python integration.py
```

### What You'll Get

1. **Complete Express.js API Server** (`expressjs/server.js`)

   - RESTful endpoints for users, products, and orders
   - Automatic OpenAPI specification generation
   - Interactive Swagger UI documentation
   - Production-ready error handling and validation

2. **Framework-Agnostic Python Integration** (`express_integration_example.py`)

   - Loads OpenAPI spec from any source (Express, FastAPI, etc.)
   - Generates AI tools automatically
   - Demonstrates tool validation and usage
   - Shows configuration options and best practices

3. **Live API Testing**
   - Test endpoints directly via curl or browser
   - View interactive documentation at http://localhost:3000/api-docs
   - Download OpenAPI spec at http://localhost:3000/api_spec.json

## Key Benefits Demonstrated

### Framework Agnostic

- Works with Express.js, FastAPI, or any framework that generates OpenAPI specs
- No framework-specific dependencies in Python code
- Consistent tool generation regardless of backend technology

### Automatic API Discovery

- Automatically detects all API endpoints from OpenAPI specification
- Generates properly typed AI tools with validation
- Handles complex request/response schemas

### Production Ready

- Environment-based configuration
- Selective endpoint exposure (exclude admin/internal APIs)
- Robust error handling and fallback mechanisms
- Clear separation between public and internal APIs

## Example API Calls

Once the Express server is running:

```bash
# Get users with pagination
curl "http://localhost:3000/api/v1/users?limit=5&offset=0"

# Create a new user
curl -X POST "http://localhost:3000/api/v1/users" \
  -H "Content-Type: application/json" \
  -d '{"name": "John Doe", "email": "john@example.com", "age": 30}'

# Get products with filtering
curl "http://localhost:3000/api/v1/products?category=Electronics&max_price=50"

# Create an order
curl -X POST "http://localhost:3000/api/v1/orders" \
  -H "Content-Type: application/json" \
  -d '{
    "user_id": 1,
    "items": [{"product_id": 1, "quantity": 2}],
    "shipping_address": {
      "street": "123 Main St",
      "city": "Anytown",
      "state": "CA",
      "zip_code": "12345"
    }
  }'
```

## AI Chat Integration

The generated tools enable natural language interactions:

```
User: "Show me the first 5 users"
AI: Calls get_api_v1_users with limit=5

User: "Create a user named Alice with email alice@test.com"
AI: Calls post_api_v1_users with the provided data

User: "What electronics products cost less than $50?"
AI: Calls get_api_v1_products with category=Electronics&max_price=50
```

## Configuration Options

```python
# Framework-agnostic configuration
generator = create_tools_generator_from_spec(
    openapi_spec_file="expressjs/express_api_spec.json",
    allowed_paths=["/api/v1/users", "/api/v1/products", "/api/v1/orders"],
    excluded_paths=["/internal", "/admin"],
    api_base_url="http://localhost:3000",  # Auto-detected from spec
    model_id="us.anthropic.claude-sonnet-5",
)
```

## Environment Variables

```bash
# .env file configuration
AUTOCHAT_OPENAPI_SPEC_FILE=./expressjs/api_spec.json
AUTOCHAT_API_BASE_URL=http://localhost:3000
AUTOCHAT_ALLOWED_PATHS=/api/v1/users,/api/v1/products,/api/v1/orders
AUTOCHAT_EXCLUDED_PATHS=/internal,/admin
AUTOCHAT_PROVIDERS='[{"id":"bedrock","type":"bedrock","label":"Amazon Bedrock","region":"us-east-1","default_model":"us.anthropic.claude-sonnet-5"}]'  # region and default model
```

## Next Steps

1. **Explore the Code**: Start with `expressjs/server.js` to see OpenAPI generation
2. **Test the Integration**: Run `express_integration_example.py` to see tool generation
3. **Try SSO**: Run `sso_okta_example.py` or `sso_azure_ad_example.py` with your IdP
4. **Add Your Framework**: Use the same patterns with Django, Flask, Next.js, etc.
5. **Integrate with AWS Bedrock**: Set up AWS credentials for AI chat capabilities
6. **Production Deployment**: Configure for your production environment

## SSO Authentication Examples

The `sso_okta_example.py` and `sso_azure_ad_example.py` files demonstrate SSO integration using OAuth2 Authorization Code flow with PKCE.

```bash
# 1. Configure your IdP (see file headers for setup instructions)
# 2. Set environment variables
export AUTOCHAT_SSO_ENABLED=true
export AUTOCHAT_SSO_CLIENT_ID=<your-client-id>
export AUTOCHAT_SSO_DISCOVERY_URL=<your-oidc-discovery-url>
export AUTOCHAT_SSO_SESSION_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")
# Must match the Vite UI's origin (port 3000), not the backend's port 8000 — the IdP
# callback must also be registered as http://localhost:3000/chat/auth/callback
export AUTOCHAT_SSO_PUBLIC_BASE_URL=http://localhost:3000

# 3. Run the example (backend, port 8000)
python examples/sso_okta_example.py

# 4. In another shell, start the frontend dev server (defaults to port 3000)
cd frontend && npm run dev

# 5. Open http://localhost:3000/chat/ui/ — click "Login with SSO"
```

For full SSO documentation, see the [SSO wiki page](../docs/wiki/sso.md).

## Support for Other Frameworks

The same approach works with:

- **FastAPI**: Already generates OpenAPI specs automatically
- **Django REST Framework**: With `drf-spectacular` or similar
- **Flask**: With `flask-restx` or `apispec`
- **Next.js API Routes**: With custom OpenAPI generation
- **Spring Boot**: With SpringDoc OpenAPI
- **Any framework**: That can generate/export OpenAPI 3.0 specifications

The key is having an OpenAPI specification - the Python integration is completely framework-agnostic!
