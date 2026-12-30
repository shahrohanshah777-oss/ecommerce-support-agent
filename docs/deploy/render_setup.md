# Render setup (one time)

Two free Render web services run the same GHCR image: **staging** and **production**. CI deploys a specific digest to each through its **deploy hook**. Nothing here needs a payment method. If Render asks for one at any step, stop: the plan's fallback applies (`decisions.md`, Phase 0).

The image is `ghcr.io/shahrohanshah777-oss/ecommerce-support-agent`. Each push to `main` adds a tag equal to the commit's full git SHA (see the `deploy` workflow's summary).

## 0. Check that the image is public

Open GitHub → your profile → **Packages** → `ecommerce-support-agent` → **Package settings**. Under "Danger Zone", visibility should be **Public**. If it is Private, choose **Change visibility → Public**. GitHub doesn't let a public package become private again, and that was approved (`decisions.md`, Phase 3).

## 1. Create the staging service

Render dashboard → **New → Web Service → Existing image**.

| Setting | Value |
|---|---|
| Image URL | `ghcr.io/shahrohanshah777-oss/ecommerce-support-agent:<full git SHA>`, from the `deploy` run on main |
| Credentials | none (public image) |
| Name | `ecommerce-support-agent-staging` |
| Region | Singapore, closest to the users of an Indian e-commerce site. Use the same region for both services. |
| Instance type | **Free** |
| Environment variables | `APP_ENV` = `staging` |
| Health check path (Advanced) | `/ready` (check it afterwards under Settings → Health Checks: on 2026-12-30 it turned out to be unset on both services, so deploys switched traffic as soon as the port opened; see `measurements/phase7/wake_and_health_check.md`) |

- **Don't set** `REAL_MODE_AVAILABLE` or `GROQ_API_KEY` on staging. Staging stays mock-only: Groq's quota is per organisation and is needed by production and the release eval.
- **`ADMIN_TOKEN` is optional.** Without it, `/add-document` is disabled (403), which is the safe default.
- **The service name avoids the brand name.** The demo is a personal project, not a Nykaa service.

## 2. Create the production service

The same steps, with:

| Setting | Value |
|---|---|
| Name | `ecommerce-support-agent` |
| Environment variables | `REAL_MODE_AVAILABLE` = `true`. `GROQ_API_KEY` = your Groq key, typed into Render's form: never into chat, a file or GitHub. |

`APP_ENV` is already `production` in the image.

## 3. Give each service's deploy hook to GitHub

For each service: Render → the service → **Settings** page → **Deploy** section → **Deploy Hook**, then copy the URL. It contains a key, so treat it as a secret.

Then GitHub → the repository → **Settings → Environments**:

| Environment | Secret `RENDER_DEPLOY_HOOK` | Variable `SERVICE_URL` |
|---|---|---|
| `staging` | the staging service's deploy hook URL | `https://<staging service>.onrender.com` |
| `production` | the production service's deploy hook URL | `https://<production service>.onrender.com` |

`SERVICE_URL` is not secret. It is set with `gh variable set` once the URLs are known.

## 4. First deploy

Re-run the failed `deploy-staging` job of the latest `deploy` run on main (Actions → deploy → Re-run failed jobs). It deploys that run's digest to staging and runs the smoke tests.
