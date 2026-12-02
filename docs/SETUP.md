# One-time setup

You do this once. Everything here is free. Button names on GitHub's, Google's and Meta's sites change now and then, so a label may differ slightly.

---

## Part 0: Open your dashboard

1. **Switch the dashboard on.** In this repo: Settings → Pages → under "Build and deployment" choose **Deploy from a branch**, branch **main**, folder **/docs** → Save. After a minute or two the dashboard is at **https://s-shorts.github.io/space/**
2. **Make your GitHub key.** The dashboard's first screen lists the steps. The key needs Contents, Secrets and Actions set to "Read and write" for this repo only. Paste it into the dashboard. It is kept in your browser on that device and nowhere else; do not share it.

All the keys below are pasted into the dashboard's **Channels** tab. It encrypts them and saves them as GitHub secrets; nobody can read them back, not even you.

---

## Part A: Instagram (works straight away, no review needed)

Posting to your own account needs no Meta App Review.

1. **Make the Instagram account professional.** In Instagram: Settings → Account type and tools → Switch to professional account → Creator. Free.
2. **Create a Meta app.** Go to developers.facebook.com → My Apps → Create App. Pick the Instagram use case ("Manage messaging & content on Instagram").
3. In the app, open **Instagram → API setup with Instagram login**.
4. **Add yourself as a tester.** App roles → Roles → Add People → Instagram Tester → your Instagram username. Then in Instagram: Settings → Apps and websites → Tester invites → Accept.
5. Back in **API setup with Instagram login**, under "Generate access tokens", add your account and press **Generate token**. Allow the content publishing permission (`instagram_business_content_publish`). Copy the token and the Instagram user ID shown beside the account.
6. In the dashboard → Channels → your Instagram channel → "Add the key": paste the token and save. Then set the channel to **On**.

### If your app has no "API setup with Instagram login" (new Meta apps, 2026)

New Meta apps only offer "API setup with Facebook login" and "API setup with unified login". Use Facebook login; the scheduler accepts its tokens too.

1. Make a free Facebook Page (any name), and link your Instagram professional account to it: Page → Settings → Linked accounts → Instagram → Connect.
2. In the app: Use cases → Manage messaging & content on Instagram → Customize → **API setup with Facebook login** → add the required permissions.
3. Open the Graph API Explorer (developers.facebook.com/tools/explorer). Pick your app, then "Get User Access Token" with `instagram_basic`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement`, `business_management`. Allow your Page and Instagram account.
4. Click the blue (i) next to the token → Open in Access Token Tool → **Extend Access Token**, and copy the new long-lived token.
5. Back in the Explorer, paste that token, run `me/accounts`, and copy the `access_token` of your Page. This Page token does not expire.
6. Dashboard → Channels → your Instagram channel → Add the key: paste the Page token, save, switch On.

**More Instagram accounts.** Add each one as an Instagram Tester on the same Meta app (step 4), generate its token (step 5), then in the dashboard use "Add a channel" and paste that token.

**Token renewal.** Instagram tokens last 60 days. To have them renewed automatically every week, save a GitHub key as a secret named `GH_PAT` (repo Settings → Secrets and variables → Actions → New repository secret). A key like the dashboard one works; it needs **Secrets: Read and write**. Without it, repeat step 5 every 60 days.

---

## Part B: YouTube

### B1. Create the Google project
1. Go to console.cloud.google.com, sign in with the Google account that owns the channel, and create a new project (for example "Shorts Scheduler").
2. APIs & Services → Library → search **YouTube Data API v3** → Enable.
3. APIs & Services → OAuth consent screen: user type **External**, app name, your email. Add the scope `https://www.googleapis.com/auth/youtube.upload`.
4. On the same screen press **Publish app** so the status is "In production". If it stays in "Testing", the sign-in expires every 7 days.
5. APIs & Services → Credentials → Create credentials → **OAuth client ID** → type **Web application**. Under "Authorized redirect URIs" add exactly:
   `https://developers.google.com/oauthplayground`
   Copy the **Client ID** and **Client secret**.

### B2. Connect your channel (no code needed)
1. Open developers.google.com/oauthplayground.
2. Click the gear icon (top right) → tick **Use your own OAuth credentials** → paste the Client ID and Client secret.
3. On the left, in "Input your own scopes", paste `https://www.googleapis.com/auth/youtube.upload` → **Authorize APIs**.
4. Choose your channel. Google shows an "unverified app" warning because it is your own private app: Advanced → Go to (app name) → Allow.
5. Press **Exchange authorization code for tokens** and copy the **Refresh token**.

### B3. Add the keys in the dashboard
In Channels:
- "Google app keys": paste the Client ID and Client secret (once, shared by all YouTube channels).
- Your YouTube channel → "Add the key": paste the Refresh token.
- Set the channel to **Private test** for now.

With Private test, uploads work but nobody else can see them. Use it to check everything is connected.

**More YouTube channels.** Repeat B2 for each channel (choose that channel in step 4), then in the dashboard use "Add a channel" and paste its Refresh token. The Google app keys stay the same.

### B4. Go public
Since 2 November 2026 Google no longer locks uploads from unaudited projects as private, so no audit is needed. After one Private test upload has worked, set the channel to **Public** in the dashboard. Check the first public video in YouTube Studio a few minutes after it posts to confirm it shows as Public.

---

## Check it works

In the dashboard, add a video and press **Post now**, or wait for its time. The top of the dashboard shows whether the last check went fine. Full logs are in the repo's Actions tab.


## Translated YouTube titles (optional)
`enqueue.py --localizations FILE.json` stores translated titles and descriptions with the video, for example `{"hi": {"title": "...", "description": "..."}, "es": {...}}` (codes: hi, es, pt, fil, fr, de, id, ar, ja, ko and more). The poster sends them to YouTube with the upload, so viewers see the title in their own language, and sets the default language to English if none is given. If YouTube ever refuses the translations, the video is still posted without them.
