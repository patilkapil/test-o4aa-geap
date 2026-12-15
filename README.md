# O4AA GEP — Setup Guide

A demo that connects **Okta identity** to a **Gemini Enterprise Platform agent** end-to-end, with no static credentials and a full security control stack.

---

## What this demo shows

A user signs in with Okta. Their identity flows all the way through to the MCP tool call.

```
Browser
  → Okta (OIDC login)
  → Flask Web App (localhost:5000)
      → Google WIF token exchange  ← Okta ID token becomes a GCP access token
      → Agent Engine (Gemini Enterprise Platform)
          → Agent Gateway ──────────────────────────→ MCP Server (Cloud Run)
               │                                           ↑
               │ [side-channel per request]                │
               ↓                                    mutated headers
              XAA Extension (mcp-debugger)          (x-mcp-bearer injected)
              performs Okta Cross-App Access
              token exchange, returns headers
```

Security controls:
- **Model Armor** — inspects every prompt; blocks PII/jailbreak and triggers Okta risk workflow + agent deactivation
- **Okta Cross-App Access (XAA)** — short-lived MCP access tokens, delegated from the user's identity at runtime
- **Workload Identity Federation** — web app authenticates to GCP using Okta tokens; no service account key files

---

## Architecture

The flow has two parts: a **one-time setup** that connects the agent to Okta, and a **runtime flow** that happens on every user request.

### Part 1: Setup (one-time)

![Setup flow](docs/setup.png)

1. **Register agent:** The GEP Agent is deployed and registered in the Google Cloud **Agent Registry**.
2. **Import (sync) agents from GEP:** Okta imports the agent from the Agent Registry and creates an **AI Agent Identity**.
3. **Owner assigned:** A user in Okta is assigned as the owner of the AI Agent Identity.
4. **Resource access:** The AI Agent Identity is given access to the MCP server, APIs and agents registered in Okta.
5. **Protects / issues tokens:** The Okta **AuthZ Server** protects those resources and issues the tokens used to access them.

### Part 2: Runtime (every request)

![Runtime flow](docs/runtime.png)

6. **User login:** The user signs in with Okta. Their `id_token` is passed to the agent as the `X-User-Token` header.
7. **Scan prompt / verdict:** Before the model runs, the agent sends the prompt to **Model Armor** and gets back a verdict.
   - **7.1 On MATCH_FOUND:** If the prompt is flagged, the agent blocks the request and calls the Okta Management API to deactivate the agent's Okta app (the kill switch). The next token exchange then fails (see the red path on the right of the diagram).
8. **Egress:** If the prompt is clean, the agent sends its outbound MCP request to the **Agent Gateway**.
9. **Process request / inject bearer:** The gateway sends the request to the **Service Extension**, which adds the `x-mcp-bearer` header and hands it back.
   - **9.1 XAA token exchange:** To get that token, the extension exchanges the user's ID token with the Okta AuthZ Server (ID token → ID-JAG → access token). If the Okta app has been deactivated, this exchange fails and no token is issued.
10. **Forward with bearer:** The gateway forwards the request, with the bearer token, to the **MCP server** on Cloud Run.

> The diagrams are in `docs/` as PNG and SVG files (`setup.png`, `runtime.png`).

---

## Read this before you start

**The setup has a specific order.** You must deploy the agent to GEP first, then import it into Okta. The agent is registered under **Directory → AI Agents** in Okta — the credentials from that entry are used everywhere (web app login, XAA token exchange, agent deactivation).

You will collect values along the way and store them in `.env`. Every time a step produces a value you need later, it is marked like this:

> 📋 **Copy:** `VARIABLE_NAME` = the value you just saw

And every time a step uses a value from earlier, it is marked like this:

> ↩ **From Step X:** `VARIABLE_NAME`

---

## Prerequisites

**Local machine:**
- **Google Cloud project** with billing enabled — GCP Console → **Billing → Link a billing account**. Note your `PROJECT_ID` and `PROJECT_NUMBER`
- **GCP Org ID** — run: `gcloud organizations list` → note `ORG_ID`
- **Okta tenant** (developer.okta.com for a free tenant)
- **Google Cloud CLI** — [install](https://cloud.google.com/sdk/docs/install), then:
  ```bash
  gcloud config configurations create o4aa-new
  gcloud auth login
  gcloud auth application-default login
  gcloud config set project YOUR_PROJECT_ID
  ```
- **uv** (Python package manager) — required by `agent/deploy.sh`: run `curl -LsSf https://astral.sh/uv/install.sh | sh` in your local terminal

**Google Cloud Shell** (for Step 12 only):
- No setup needed — gcloud and Docker are pre-installed

---

## Step 1 — Enable GCP APIs

_Cloud Shell (run both commands):_
```bash
gcloud services enable \
  agentidentity.googleapis.com \
  agentregistry.googleapis.com \
  aiplatform.googleapis.com \
  apphub.googleapis.com \
  apptopology.googleapis.com \
  artifactregistry.googleapis.com \
  cloudapiregistry.googleapis.com \
  cloudbuild.googleapis.com \
  cloudtrace.googleapis.com \
  compute.googleapis.com \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  iap.googleapis.com \
  logging.googleapis.com \
  modelarmor.googleapis.com \
  monitoring.googleapis.com \
  certificatemanager.googleapis.com \
  networksecurity.googleapis.com \
  networkservices.googleapis.com \
  observability.googleapis.com \
  run.googleapis.com
```
```bash
gcloud services enable sts.googleapis.com
```

> **Note:** The GCP Console may show an "Enable APIs for full platform capabilities" banner with a few APIs still not enabled (Dataform, Notebooks, App Lifecycle Manager, etc.). Just click Enable.

---

## Step 2 — Deploy the MCP Server to Cloud Run

Before running, set these in `.env`:
```
GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID
GOOGLE_CLOUD_LOCATION=us-central1
ORG_ID=YOUR_ORG_ID   # gcloud organizations list
```

_Local terminal (from repo root):_
```bash
bash mcp_server/deploy.sh
```

When complete it prints the Cloud Run URL.

> 📋 **Copy:** `MCP_SERVER_URL` = `https://transaction-mcp-server-XXXXX-uc.a.run.app`
> You'll need this in Step 3 (Agent Registry URL) and again in Step 7 (Okta audience).

---

## Step 3 — Register the MCP Server in Agent Registry

This is done in the GCP Console (one-time only).

1. Go to **GCP Console → Agent Platform → Agent Registry → MCP Servers → Add MCP Server**
2. Fill in:
   - **Name:** `transaction-mcp-server`
   - **Description:** `Bank transaction lookup MCP server`
   - **Region:** `us-central1`
   - **MCP Server URL:** `YOUR_MCP_SERVER_URL/mcp` ← note the `/mcp` at the end (↩ from Step 2)
   - **JSON field:** paste the full contents of `mcp_server/schema.json`
3. Click **Save**
4. Note the **ID** assigned to the server (not the display name you typed — it's the system-assigned ID shown in the Overview Section under Code Snippet, e.g. `agentregistry-XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX`)
5. Click the **Tools** tab and confirm `get_transaction` is listed — if it's missing, the schema.json was not parsed correctly; re-check the JSON you pasted.

> 📋 **Copy:** `MCP_SERVER_NAME` = the system-assigned ID (e.g. `agentregistry-XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX`)

Set in `.env`:
```
MCP_SERVER_NAME=agentregistry-XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX
MCP_SERVER_URL=https://transaction-mcp-server-XXXXX-uc.a.run.app
```

---

## Step 4 — Create the Agent Gateway

The gateway is named `us-central1-gw` — this name is referenced throughout the rest of the setup.

1. Go to **GCP Console → Agent Platform → Agents → Agent Gateway → Add Gateway**
2. Set **Name** to `us-central1-gw` and **Region** to `us-central1`
3. Leave all other options at their defaults without changing anything
4. Click **Add Gateway**

Set in `.env`:
```
AGENT_GATEWAY_NAME=us-central1-gw
```

---

## Step 5 — Deploy the ADK Agent to Agent Engine

We're deploying the agent now so it can be imported into Okta in a later step. The Okta kill switch variables are not available yet — set them as placeholders for now. You'll be told exactly when to replace them and redeploy as you progress through the setup.

Set these in `.env` before running:
```
GEMINI_AGENT_LOCATION=us-central1
OKTA_MGMT_API_TOKEN=REPLACE_ME
OKTA_AGENT_APP_ID=REPLACE_ME
OKTA_DOMAIN=REPLACE_ME
```

Deploy:

_Local terminal (from repo root):_
```bash
bash agent/deploy.sh
```

Takes ~5 minutes. When complete, the script writes `GEMINI_AGENT_RESOURCE_NAME` back to `.env` automatically. If it prints "Could not auto-detect resource name", find the value in GCP Console → Agent Engine and set it manually.

> 📋 **Copy:** `GEMINI_AGENT_RESOURCE_NAME` = written to `.env` automatically, e.g. `projects/PROJECT_ID/locations/us-central1/reasoningEngines/XXXXXXXXX`

> **Important:** Always use `bash agent/deploy.sh` — do not invoke `uv run adk deploy` directly.

> **Note:** `deploy.sh` generates `agent/agent_engine_config.json` from your `.env` on every run (gateway path, `MCP_SERVER_NAME`, and the Okta kill-switch values). You don't create or edit it by hand. It contains your Okta token, so it is git-ignored and never committed.

---

## Step 6 — Grant IAM to the Agent

The agent principal set is auto-provisioned by Google on first deployment. Run these after Step 5 completes:

Substitute your values first. Note: `PROJECT_NUMBER` is the numeric ID (e.g. `12121212`), not the project name. Find it in **GCP Console → Home → Project info card**, or run:
```bash
gcloud projects describe YOUR_PROJECT_ID --format="value(projectNumber)"
```

_Cloud Shell:_
```bash
export PROJECT_ID=YOUR_PROJECT_ID
export PROJECT_NUMBER=YOUR_NUMERIC_PROJECT_NUMBER
export ORG_ID=YOUR_ORG_ID
```
```bash
# Allow the agent to discover MCP servers from Agent Registry
gcloud projects add-iam-policy-binding ${PROJECT_ID} --member="principalSet://agents.global.org-${ORG_ID}.system.id.goog/attribute.platformContainer/aiplatform/projects/${PROJECT_NUMBER}" --role="roles/agentregistry.viewer"

# Allow the agent to call Model Armor
gcloud projects add-iam-policy-binding ${PROJECT_ID} --member="serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-aiplatform-re.iam.gserviceaccount.com" --role="roles/modelarmor.user"
```

---

## Step 7 — Import the Agent into Okta

**7a — Set up the Google provider connection in Okta:**
- Follow: **[Configure Gemini Enterprise Agent Platform for AI agent imports](https://help.okta.com/oie/en-us/content/topics/ai-agents/ai-agent-configure-google.htm)**
- This requires creating an OAuth 2.0 client in **GCP Console → APIs & Services → Credentials → Create OAuth 2.0 Client ID** (Web application), with redirect URI: `https://YOUR_ORG.oktapreview.com/oauth2/v1/sts/callback`
- Use the resulting GCP Client ID and Secret to complete the Okta provider configuration

**7b — Import the agent:**
- Follow: **[Import AI agents from an app](https://help.okta.com/oie/en-us/content/topics/ai-agents/ai-agent-import-agent.htm)**
- The agent will appear under **Okta Admin → Directory → AI Agents** (not under Applications)

**7c — Get the agent's credentials:**

Once imported and active, go to the agent's page:

1. Go to the **General** tab and assign an **Owner**
2. Go to the **Client registration** section:
   - `OKTA_CLIENT_ID` — already shown as the **Okta-generated client ID** (starts with `wlp`)
   - Click **Configure** next to **Client secret**, click **+ Generate secret**, copy the value (shown only once)
3. Click **Activate** to activate the agent
4. Go to the **User access** section → select **Create a new OIDC app** (default) → click **Save**
   > Note: this permanently binds the OIDC app to the agent
5. Go to **Applications → bank-transaction-agent → Activate** to activate the OIDC app (this is separate from the AI Agent)
6. Still in the OIDC app, go to **Assignments** and assign the users who will sign in through the web app
7. Go back to **Directory → AI Agents → your agent** → click **Actions → Activate** to move the agent from **Staged** to **Active**

> 📋 **Copy:** `OKTA_CLIENT_ID` = Okta-generated client ID (starts with `wlp`)

> 📋 **Copy:** `OKTA_CLIENT_SECRET` = generated secret (copy before leaving the page)

> 📋 **Copy:** `OKTA_AGENT_APP_ID` = the AI Agent's application instance ID — found in the browser URL when viewing the agent in **Directory → AI Agents**: `.../instance/0oaXXXXXXXX` — copy the `0oa...` part (this is NOT the `wlp` client ID and NOT the OIDC app ID)

**Configure sign-in redirect URI** — in **Applications → bank-transaction-agent → General tab**:
- Add **Sign-in redirect URI:** `http://localhost:5000/auth/callback`
- Ensure **Authorization Code** grant type is enabled

> 📋 **Copy:** `OKTA_ISSUER` = `https://YOUR_ORG.okta.com` OR  `https://YOUR_ORG.oktapreview.com` (org-level issuer, no `/oauth2/...` path)

> 📋 **Copy:** `OKTA_DOMAIN` = `YOUR_ORG.okta.com` OR `YOUR_ORG.oktapreview.com`(no `https://`)

Set in `.env`:
```
OKTA_CLIENT_ID=wlp...
OKTA_CLIENT_SECRET=...
OKTA_REDIRECT_URI=http://localhost:5000/auth/callback
OKTA_AGENT_APP_ID=0oa...
OKTA_ISSUER=https://YOUR_ORG.okta.com
OKTA_DOMAIN=YOUR_ORG.okta.com
```

---

## Step 8 — GCP: Workload Identity Federation

Now that you have the Okta client ID, you can create the WIF pool and bind it.

### 8a — Create the WIF pool and OIDC provider

_Cloud Shell:_
```bash
gcloud iam workload-identity-pools create okta-poool \
  --project=YOUR_PROJECT_ID \
  --location=global \
  --display-name="Okta WIF Pool"

gcloud iam workload-identity-pools providers create-oidc okta-provider \
  --project=YOUR_PROJECT_ID \
  --location=global \
  --workload-identity-pool=okta-poool \
  --issuer-uri=https://YOUR_ORG.okta.com \
  --allowed-audiences="https://YOUR_ORG.okta.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.email=assertion.email"
```

> **Note:** The `--audiences` flag tells Google STS which value to expect in the token's `aud` claim. Okta ID tokens have `aud = your Okta org URL` by default, so set this to your Okta org URL (not the client ID).

### 8b — Create a service account for the web app

_Cloud Shell:_
```bash
gcloud iam service-accounts create webapp-gemini-invoker \
  --project=YOUR_PROJECT_ID \
  --display-name="Web App → Agent Engine invoker"

gcloud projects add-iam-policy-binding YOUR_PROJECT_ID \
  --member="serviceAccount:webapp-gemini-invoker@YOUR_PROJECT_ID.iam.gserviceaccount.com" \
  --role="roles/aiplatform.user"
```

### 8c — Allow the WIF pool to impersonate the service account

_Cloud Shell:_
```bash
export PROJECT_ID=YOUR_PROJECT_ID
export PROJECT_NUMBER=YOUR_NUMERIC_PROJECT_NUMBER
```
```bash
gcloud iam service-accounts add-iam-policy-binding webapp-gemini-invoker@${PROJECT_ID}.iam.gserviceaccount.com --project=${PROJECT_ID} --role=roles/iam.workloadIdentityUser --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/okta-poool/*"
```

Set in `.env`:
```
GOOGLE_WIF_AUDIENCE=//iam.googleapis.com/projects/YOUR_PROJECT_NUMBER/locations/global/workloadIdentityPools/okta-poool/providers/okta-provider
GOOGLE_SERVICE_ACCOUNT_EMAIL=webapp-gemini-invoker@YOUR_PROJECT_ID.iam.gserviceaccount.com
GOOGLE_SUBJECT_TOKEN_TYPE=urn:ietf:params:oauth:token-type:jwt
GOOGLE_WIF_SCOPES=https://www.googleapis.com/auth/cloud-platform
```

---

## Step 9 — Okta: MCP Authorization Server

The MCP server is protected by an Okta Authorization Server.

### 9a — Create a custom Authorization Server

1. Okta Admin → **Security → API → Authorization Servers → Add Authorization Server**
2. Name: `MCP Server GEP - Bank Transaction` ← note this name, you'll select it again in Steps 9d and 9e
3. Audience: `https://YOUR_MCP_SERVER_URL.run.app/mcp` ← (↩ `MCP_SERVER_URL` from Step 2, add `/mcp`)
4. Click **Save**

> 📋 **Copy:** `MCP_OKTA_ISSUER` = Issuer URI shown on the AS settings page (e.g. `https://YOUR_ORG.okta.com/oauth2/ausXXXXXX`)

> 📋 **Copy:** `MCP_SERVER_RESOURCE` = `https://YOUR_MCP_SERVER_URL.run.app/mcp` (same as the audience you just set)

### 9b — Add the `mcp:read` scope

1. Go to the AS → **Scopes → Add Scope**
2. Name: `mcp:read`, Display name: `MCP Read Access`
3. Save

### 9c — Enable Cross-App Access

Cross-App Access allows the agent app (↩ `OKTA_CLIENT_ID` from Step 7) to exchange the user's ID token for an MCP access token.

1. Go to the MCP AS → **Access Policies → Add Policy**
2. Fill in:
   - **Name:** `MCP Agent Access Policy`
   - **Assign to:** select **The following clients** → add the agent app (`OKTA_CLIENT_ID` from Step 7)
3. Click **Create Policy**
4. Click **Add Rule** on the new policy and fill in:
   - **Rule Name:** `MCP Token Exchange Rule`
   - **Grant type:** click **Advanced >** to expand, then enable:
     - `Token Exchange` (RFC 8693)
     - `JWT Bearer` (RFC 7523)
   - Leave all other fields at their defaults
   - Click **Create rule**
Set in `.env`:
```
MCP_OKTA_ISSUER=https://YOUR_ORG.okta.com/oauth2/ausXXXXXX
MCP_OKTA_AUDIENCE=https://YOUR_MCP_SERVER_URL.run.app/mcp
MCP_SERVER_RESOURCE=https://YOUR_MCP_SERVER_URL.run.app/mcp
```

> **Note:** `MCP_OKTA_AUDIENCE` and `MCP_SERVER_RESOURCE` are the same value. Now redeploy the MCP server so it picks up the correct `OKTA_ISSUER` and `OKTA_AUDIENCE` — the MCP server was deployed in Step 2 before these were known:

_Local terminal (from repo root):_
```bash
bash mcp_server/deploy.sh
```

### 9d — Register the MCP Server in Okta

Before the MCP server can be added to the agent, it must be registered in Okta.

1. Go to **Okta Admin → Applications and Resources → MCP Servers**
2. Click **Add custom MCP**
3. Fill in:
   - **Name:** `gcp-transaction-mcp-server`
   - **Audience / Resource URL:** `https://YOUR_MCP_SERVER_URL.run.app/mcp` (↩ `MCP_SERVER_URL` from Step 2, add `/mcp`)
4. Save
5. On the MCP server page, go to **Authorization servers → Add authorization server**
6. Select the MCP Authorization Server created in Step 9a
7. Under **Configure access**, click **Configure** next to **Cross App Access** (not Brokered consent — this uses admin-defined access with no end-user consent prompts)
8. In the Cross App Access dialog:
   - **Authorization server** will be pre-filled with `MCP Server GEP - Bank Transaction`
   - **Audience/resource URL** will be pre-filled and registered ✓
   - Under **The following OAuth scopes**, select `mcp:read`
9. Save

### 9e — Add MCP Server as a Resource Connection on the AI Agent

This tells Okta that the agent is allowed to access the MCP server.

1. Go to **Okta Admin → Directory → AI Agents → your agent**
2. Go to **Resource connections → + Add resource connection**
3. Select **MCP server** as the resource type
4. Select `gcp-transaction-mcp-server` from the dropdown (↩ registered in Step 9d)
5. Set **Resource indicator** to `https://YOUR_MCP_SERVER_URL.run.app/mcp` (↩ `MCP_SERVER_URL` from Step 2, add `/mcp`)
6. Save

---

## Step 10 — Model Armor

### Create the safety template

_Cloud Shell:_
```bash
gcloud model-armor templates create bank-agent-safety --location=us-central1 --project=YOUR_PROJECT_ID --malicious-uri-filter-settings-enforcement=enabled --pi-and-jailbreak-filter-settings-enforcement=enabled --pi-and-jailbreak-filter-settings-confidence-level=LOW_AND_ABOVE --basic-config-filter-enforcement=enabled
```

### Update the template name in agent.py

Open `agent/agent.py` and update this line with your project ID:

```python
MODEL_ARMOR_TEMPLATE = "projects/YOUR_PROJECT_ID/locations/us-central1/templates/bank-agent-safety"
```

> **Note:** Model Armor requires the **regional endpoint** `modelarmor.us-central1.rep.googleapis.com`. The global endpoint returns `TEMPLATE_NOT_FOUND` when data residency is enabled. This is already set correctly in `agent/agent.py` — do not change it.

---

## Step 11 — Agent Kill Switch

When Model Armor detects a prompt violation, the agent calls the Okta Management API to deactivate the agent app (kill switch).


1. Okta Admin → **Security → API → Tokens → Create Token**
2. Name: `agent-risk-controller`
3. Copy the token value immediately (shown only once)

> 📋 **Copy:** `OKTA_MGMT_API_TOKEN` = the token value (starts with `00`)

Set in `.env`:
```
OKTA_MGMT_API_TOKEN=00XXXXXXXXXX
OKTA_AGENT_APP_ID=0oa...   ← already set in Step 7
OKTA_DOMAIN=YOUR_ORG.okta.com   ← already set in Step 7
```

You now have all three kill switch values. Replace the `REPLACE_ME` placeholders you set in Step 5. This redeploy also picks up the Model Armor template name change from Step 10:

_Local terminal (from repo root):_
```bash
bash agent/deploy.sh
```

> **Demo note:** This uses an SSWS token — Okta's legacy API key format. It's long-lived and org-wide in scope. For production, replace this with an [Okta API Services app](https://developer.okta.com/docs/guides/implement-oauth-for-okta-serviceapp/main/) using OAuth client credentials (`okta.apps.manage` scope) or private key JWT, which gives you short-lived tokens scoped to only what this integration needs.

---

## Step 12 — Build and Deploy the XAA Extension

> **Do this in Google Cloud Shell.**
> 1. In Cloud Shell, click the **⋮ (More) → Upload** button and upload the entire `xaa_extension/` folder from your local machine.
> 2. All subsequent commands in this step run inside that uploaded folder in Cloud Shell.

The XAA extension (mcp-debugger) is a gRPC service that intercepts every Agent Gateway → MCP Server request and performs the two-step Okta token exchange, injecting the resulting MCP access token as a header before forwarding to the MCP server.

> **Debugging tip:** To iterate on `interceptor.py` without re-uploading from your local machine, edit it directly in the **Cloud Shell Editor** (pencil icon in the Cloud Shell toolbar). After saving, re-run the docker build + push commands in Step 12b and redeploy in Step 12c.

### 12a — Create Artifact Registry repository

A private Docker registry in GCP to store the extension image.

_Cloud Shell:_
```bash
gcloud artifacts repositories create o4aa-gep --repository-format=docker --location=us-central1 --description="O4AA GEP images" --project=YOUR_PROJECT_ID
```

### 12b — Build and push the Docker image

Packages the gRPC extension code into a container image and pushes it to Artifact Registry.

_Cloud Shell (from inside the `xaa_extension/` folder):_
```bash
gcloud auth configure-docker us-central1-docker.pkg.dev

docker build -t us-central1-docker.pkg.dev/YOUR_PROJECT_ID/o4aa-gep/mcp-debugger:latest .

docker push us-central1-docker.pkg.dev/YOUR_PROJECT_ID/o4aa-gep/mcp-debugger:latest
```

### 12c — Deploy to Cloud Run with environment variables

Runs the extension as a Cloud Run service and sets all required env vars in a single command.

Substitute your values first:
```bash
export PROJECT_ID=YOUR_PROJECT_ID
export OKTA_DEFAULT_ISSUER=https://YOUR_ORG.okta.com
export UPSTREAM_OKTA_ISSUER=https://YOUR_ORG.okta.com/oauth2/YOUR_MCP_AS_ID
export UPSTREAM_RESOURCE=https://YOUR-MCP-SERVER-URL.run.app/mcp
export XAA_CLIENT_ID=YOUR_OKTA_CLIENT_ID
export XAA_CLIENT_SECRET=YOUR_OKTA_CLIENT_SECRET
```

_Cloud Shell:_
```bash
gcloud run deploy mcp-debugger \
  --image=us-central1-docker.pkg.dev/${PROJECT_ID}/o4aa-gep/mcp-debugger:latest \
  --region=us-central1 \
  --use-http2 \
  --port=50051 \
  --allow-unauthenticated \
  --project=${PROJECT_ID} \
  --set-env-vars="OKTA_DEFAULT_ISSUER=${OKTA_DEFAULT_ISSUER},UPSTREAM_OKTA_ISSUER=${UPSTREAM_OKTA_ISSUER},UPSTREAM_RESOURCE=${UPSTREAM_RESOURCE},XAA_CLIENT_ID=${XAA_CLIENT_ID},XAA_CLIENT_SECRET=${XAA_CLIENT_SECRET}"
```

> `--use-http2` and `--port=50051` are required — the extension communicates via gRPC.

> **Demo note:** `XAA_CLIENT_SECRET` is passed as a plain env var for demonstration purposes only. In production, store it in [Secret Manager](https://cloud.google.com/secret-manager), mount it as a secret volume or env var reference in Cloud Run, and update `interceptor.py` to read from the mounted secret instead of `os.getenv()`.

Where:
- `UPSTREAM_OKTA_ISSUER` = `MCP_OKTA_ISSUER` (↩ Step 9a)
- `UPSTREAM_RESOURCE` = `MCP_SERVER_RESOURCE` (↩ Step 9a)
- `XAA_CLIENT_ID` = `OKTA_CLIENT_ID` (↩ Step 7)
- `XAA_CLIENT_SECRET` = `OKTA_CLIENT_SECRET` (↩ Step 7)

> 📋 **Copy:** `EXTENSION_HOST` = the Cloud Run hostname printed after deploy (no `https://`), e.g. `mcp-debugger-XXXXXXXXXX.us-central1.run.app`

### 12e — Register the authz extension

Registers the Cloud Run service as a named extension that the Agent Gateway can reference. This is a one-time registration — updates to the extension code don't require re-registering.

The real `authz_extension.yaml` is git-ignored (it holds your project-specific values), so create it from the template in the `xaa_extension/` folder you uploaded:

```bash
cp authz_extension.example.yaml authz_extension.yaml
```

Open `authz_extension.yaml` in the **Cloud Shell Editor** and substitute your values:
- `YOUR_PROJECT_ID` → your project ID
- `YOUR-EXTENSION-HOST` → hostname from Step 12c (↩ `EXTENSION_HOST`, no `https://`)

_Cloud Shell:_
```bash
gcloud beta service-extensions authz-extensions import mcp-debugger-ext --source=authz_extension.yaml --location=us-central1 --project=YOUR_PROJECT_ID --quiet
```

### 12f — Create the authz policy

Binds the extension to the Agent Gateway using a `CONTENT_AUTHZ` policy. This is what tells the Agent Gateway to call the extension as a side-channel for every request matching the MCP server hostname.

The real `authz_policy.yaml` is git-ignored (it holds your project-specific values), so create it from the template in the `xaa_extension/` folder you uploaded:

```bash
cp authz_policy.example.yaml authz_policy.yaml
```

Open `authz_policy.yaml` in the **Cloud Shell Editor** and substitute your values:
- `YOUR_PROJECT_ID` → your project ID (appears once)
- `YOUR_PROJECT_NUMBER` → your numeric project number (appears twice)
- `YOUR-MCP-SERVER-HOSTNAME` → MCP server hostname only, no `https://` (↩ Step 2)

_Cloud Shell:_
```bash
gcloud beta network-security authz-policies import mcp-debugger-policy --location=us-central1 --source=authz_policy.yaml --project=YOUR_PROJECT_ID --quiet
```

---

## Step 13 — Fill in .env

At this point you have all the values. Your `.env` should look like this:

```bash
FLASK_SECRET_KEY=<random string>

# Okta — from Step 7
OKTA_ISSUER=https://YOUR_ORG.okta.com
OKTA_CLIENT_ID=wlp...
OKTA_CLIENT_SECRET=...
OKTA_REDIRECT_URI=http://localhost:5000/auth/callback   # update after Step 14
OKTA_DOMAIN=YOUR_ORG.okta.com
OKTA_AGENT_APP_ID=0oa...
OKTA_MGMT_API_TOKEN=00...   # from Step 11
OKTA_WORKFLOWS_URL=...       # optional — from Step 11 (Okta Workflows)

# Google WIF — from Step 8
GOOGLE_SUBJECT_TOKEN_TYPE=urn:ietf:params:oauth:token-type:jwt
GOOGLE_WIF_SCOPES=https://www.googleapis.com/auth/cloud-platform
GOOGLE_WIF_AUDIENCE=//iam.googleapis.com/projects/YOUR_PROJECT_NUMBER/locations/global/workloadIdentityPools/okta-poool/providers/okta-provider
GOOGLE_SERVICE_ACCOUNT_EMAIL=webapp-gemini-invoker@YOUR_PROJECT_ID.iam.gserviceaccount.com

# Google Cloud — your project values
GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID
GOOGLE_CLOUD_LOCATION=us-central1
ORG_ID=YOUR_ORG_ID

# MCP Server — from Steps 2, 3, 9
MCP_SERVER_NAME=transaction-mcp-server
MCP_SERVER_URL=https://...
MCP_OKTA_ISSUER=https://YOUR_ORG.okta.com/oauth2/ausXXXXXX
MCP_SERVER_RESOURCE=https://YOUR-MCP-SERVER-URL.run.app/mcp

# Agent Gateway — from Step 4
AGENT_GATEWAY_NAME=us-central1-gw

# Agent Engine — written automatically by agent/deploy.sh
GEMINI_AGENT_RESOURCE_NAME=projects/...
GEMINI_AGENT_LOCATION=us-central1
```

---

## Step 14 — Run the Web App Locally

The web app runs on localhost — no Cloud Run deployment needed.

Set the redirect URI in `.env`:
```
OKTA_REDIRECT_URI=http://localhost:5000/auth/callback
```

In Okta Admin → your app (↩ Step 7) → **General → Edit** → confirm the Sign-in redirect URI includes `http://localhost:5000/auth/callback` → Save.

Install dependencies and run:

_Local terminal:_
```bash
cd webapp
pip install -r requirements.txt
python run.py
```

Open `http://localhost:5000` in your browser.

---

## Step 15 — Verify end-to-end

1. Open the web app URL in a browser
2. Sign in with Okta
3. Click **Lookup via MCP** → should return transaction details
4. Click **Prompt Inspection** → should be blocked by Model Armor

### What to check in logs

| Component | Where |
|---|---|
| MCP Server | Cloud Run → `transaction-mcp-server` → Logs |
| XAA Extension | Cloud Run → `mcp-debugger` → Logs (look for `XAA token exchange complete`) |
| Agent | GEP Console → Agent Registry → Agent Engine → your agent → Logs |
| Web App | Terminal running `python run.py` |

> **Demo note:** The XAA extension logs the full Okta token exchange responses, including partial token values. This is intentional — it lets you follow exactly what is happening during the two-step flow. In production, strip token values from logs before enabling persistent log storage.

---

## Demo shortcuts — address before production

This is a proof of concept. The following are deliberate shortcuts and need hardening before real use:

| Area | Current behaviour | Before production |
|---|---|---|
| Flask secret | `FLASK_SECRET_KEY` falls back to `dev-secret-change-me` | Always set a strong random value; fail on startup if unset |
| Session storage | Okta access and ID tokens are stored in Flask's signed (not encrypted) session cookie | Keep tokens server-side; put only a session ID in the cookie |
| Cookie flags | `Secure`, `HttpOnly`, `SameSite` not explicitly set | Set all three |
| Extension failure mode | XAA extension policy uses `failOpen: true`, so if the extension is down the request goes through with `X-User-Token` still attached | Use `failOpen: false`, or make the MCP server reject/strip `X-User-Token` |
| Logout | `/auth/logout` clears the local session only; tokens are not revoked at Okta | Call Okta's revocation endpoint and end the Okta session |
| Expiry / refresh | ID token expiry is not checked and there is no refresh flow | Check `exp`, refresh or re-authenticate before calling the agent |
| Kill switch | Uses a long-lived Okta SSWS API token (`OKTA_MGMT_API_TOKEN`) | Use OAuth service-app credentials with least-privilege scopes, stored in Secret Manager |
| Logging | Verbose logging is left on intentionally so the flow is easy to debug and demonstrate. The webapp (`webapp/app/auth/routes.py`) prints the full Okta access and ID tokens, the MCP server (`mcp_server/main.py`) logs all incoming request headers (including `Authorization`, `x-mcp-bearer` and `X-User-Token`), and the XAA extension (`xaa_extension/interceptor.py`) prints the first 300 characters of the Okta token-exchange responses | Remove these statements or redact tokens and sensitive headers; never log credentials in a real deployment, and treat logs from demo runs as sensitive |

---

## Redeployment reference

| What changed | Command |
|---|---|
| `agent/agent.py` | `bash agent/deploy.sh` |
| `mcp_server/main.py` | `bash mcp_server/deploy.sh` |
| `webapp/**` | Restart `python run.py` |
| `xaa_extension/interceptor.py` | Docker build + push in Cloud Shell, update env vars in Cloud Run console |
| XAA routes only (no code change) | Update `XAA_ROUTES` env var in Cloud Run console (no rebuild needed) |

---

## Common failure points

| Symptom | Cause | Fix |
|---|---|---|
| `subject_token is invalid` on XAA Step 1 | Stale Okta ID token in session | Sign out and back in |
| `HTTP 400` on XAA Step 1 | `upstream_resource` missing `/mcp` | Check `XAA_ROUTES` — resource must end in `/mcp` |
| `HTTP 404` on Okta deactivate | Using Client ID instead of App ID | App ID starts `0oa...` — find in Okta console URL |
| `TEMPLATE_NOT_FOUND` from Model Armor | Using global endpoint | `agent.py` must use `modelarmor.us-central1.rep.googleapis.com` |
| Agent deploy exceeds 8 MB | `.venv` inside `agent/` | Delete `agent/.venv`, run deploy from repo root |
| `400 INVALID_ARGUMENT` on agent deploy | Empty string env var | Ensure all `.env` vars are set before deploying |
| XAA extension crashes on startup | Wrong env var name or JSON has newlines | Env var must be `XAA_ROUTES` (not `XAA_ROUTES_JSON`), paste as single line |
| `403` calling Agent Engine | Missing IAM grant | Run `agentregistry.viewer` grant from Step 6 |
| XAA routes show `single-target env vars` in logs | `XAA_ROUTES` not set | Check env var name in Cloud Run console |

---

## Key files reference

```
agent/agent.py               — ADK agent, Model Armor callback, MCP toolset wiring
agent/deploy.sh              — deploys/updates agent on Agent Engine
mcp_server/main.py           — FastMCP server with get_transaction tool
mcp_server/schema.json       — paste into Agent Registry Console during Step 3
mcp_server/deploy.sh         — deploys MCP server to Cloud Run
xaa_extension/interceptor.py — gRPC extension: Okta XAA token exchange
webapp/run.py                 — start the web app locally: python run.py
webapp/app/agent/client.py   — calls Agent Engine REST API with WIF token
webapp/app/auth/             — Okta OIDC login flow
webapp/app/google_wif/       — Okta → Google WIF token exchange
.env                         — all secrets and config (never commit to git)
deploy_commands.txt          — single-line reference commands for quick redeployment
```
