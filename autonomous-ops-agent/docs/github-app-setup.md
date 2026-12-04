# GitHub App setup

The GitHub reviewer agent opens draft pull requests through a GitHub App. The app never
sees a password or personal token: the agent signs a short request with the app's private key
and gets back a token that expires after an hour and works on this repository only.

This takes about 10 minutes and is done by hand.

## 1. Create the app

1. GitHub → **Settings → Developer settings → GitHub Apps → New GitHub App**.
2. **GitHub App name:** for example `autonomous-ops-reviewer` (names are unique across GitHub).
3. **Homepage URL:** the repository URL.
4. **Webhook:** clear **Active**. The agent calls GitHub; GitHub never calls the agent, so
   nothing has to be reachable from the internet.
5. **Repository permissions**, and nothing else:

   | Permission | Access | Why |
   | --- | --- | --- |
   | Contents | Read and write | Create a branch and commit the proposed change |
   | Pull requests | Read and write | Open the draft pull request |
   | Metadata | Read-only | Required by GitHub |

   Leave **Workflows** and **Administration** at *No access*, so the agent cannot change CI or
   repository settings.
6. **Where can this GitHub App be installed?** → **Only on this account**.
7. **Create GitHub App**. Note the **App ID**.
8. **Generate a private key**. A `.pem` file downloads. Keep it outside the repository folder.

## 2. Install it on this repository only

**Install App → Only select repositories →** this repository. The page you land on ends in
`/installations/<number>`; that number is the installation ID. It is not a secret.

## 3. Protect `main`

Repository **Settings → Branches → Add rule** for `main`: require a pull request before
merging, and do not let the app bypass it. The agent can propose; only a person can merge.

## 4. Store the key in Secret Manager

After `./scripts/bootstrap.sh` has enabled Secret Manager:

```bash
gcloud secrets create github-app-private-key \
  --data-file=path/to/key.pem --project=gcp-operations-agent
printf '%s' 'YOUR_APP_ID' | gcloud secrets create github-app-id \
  --data-file=- --project=gcp-operations-agent
```

Then delete the local `.pem` file. If the key is ever exposed, generate a new one on the app
page, store it as a new secret version, and delete the old key on GitHub.
