# Connecting YouTube University to your Google account

YouTube University creates and updates playlists on **your** YouTube account through Google's official OAuth 2.0 flow. To do that it needs your own free Google Cloud OAuth client — a one-time, roughly five-minute setup. You do not need to pay anything or enable billing.

> **Why can't it just ask for my password?** Google (rightly) does not let apps type your password into automated browsers. Instead, clicking **Sign in with Google** opens your normal browser, you approve access on Google's page, and the app receives a refresh token. YouTube University never sees your password.

---

## Step 1 — Create (or choose) a Google Cloud project

1. Open <https://console.cloud.google.com/> and sign in with the Google account that owns your YouTube channel.
2. At the top of the page, click the project selector → **New project**.
3. Name it something like `YouTube University` and click **Create**.
4. Make sure the new project is selected in the project selector.

## Step 2 — Enable the YouTube Data API v3

1. Go to **APIs & Services → Library** (or open <https://console.cloud.google.com/apis/library>).
2. Search for **YouTube Data API v3**, open it and click **Enable**.
3. If you later see *`403 accessNotConfigured`*, this step was done in a different project than the one that owns your OAuth client — check the project selector.

## Step 3 — Configure the OAuth consent screen

1. Go to **APIs & Services → OAuth consent screen** (<https://console.cloud.google.com/apis/credentials/consent>).
2. User type: **External** → **Create**.
3. Fill in the required fields:
   - **App name**: `YouTube University`
   - **User support email**: your email
   - **Developer contact information**: your email
   - You can leave the logo, domains and links empty.
4. **Scopes**: nothing to add manually — the app requests only `https://www.googleapis.com/auth/youtube` at sign-in. (If the wizard insists, click *Add or remove scopes* → manually add `.../auth/youtube` → Update.)
5. **Test users** (while the app is in *Testing*): click **Add users** and add your own Google account (the one with the YouTube channel).
6. Back on the consent-screen summary, set **Publishing status** to **In production** once your own sign-in works.

> **Why "In production"?** In *Testing* mode Google expires refresh tokens after **7 days**, so you would have to sign in again every week. An app in production used only by you keeps its refresh token valid (you may need to click through an "unverified app" warning — see below). Publishing does not require Google review for personal use; review only applies before external users see a verification badge.

## Step 4 — Create the OAuth client (Desktop app)

1. Go to **APIs & Services → Credentials** (<https://console.cloud.google.com/apis/credentials>).
2. Click **+ Create credentials → OAuth client ID**.
3. Application type: **Desktop app**. Name it `YouTube University desktop`.
4. Click **Create**, then **Download JSON** in the popup (or the download icon next to the client in the list).

The downloaded file has a name like `client_secret_1234-abcd.apps.googleusercontent.com.json`. It contains an `"installed"` section with your `client_id` and `client_secret`.

## Step 5 — Give the file to YouTube University

Choose either way:

- **In the app**: click **Sign in with Google** → **Select client_secret.json…** → pick the downloaded file. The app copies it to the project folder as `client_secret.json`.
- **Manually**: copy the downloaded file to the project folder (the folder containing `app.py`) and rename it to `client_secret.json`.

The app finds any file matching `client_secret*.json` in the project folder or `data/`, or a path in the `client_secret_path` setting / the `YTU_CLIENT_SECRET` environment variable.

Then click **Sign in with Google** again. Your browser opens a Google consent page:

1. Choose the Google account that owns your YouTube channel.
2. If you see **"Google hasn't verified this app"** (because it is your own app in production), click **Advanced → Go to YouTube University (unsafe)** — it is your own OAuth client, safe to continue. In *Testing* mode you may instead be asked to confirm you are a test user.
3. Tick the permissions checkbox (manage your YouTube account) and click **Continue**.
4. The browser tab shows *"YouTube University is signed in. You can close this tab."* The app header changes to **● Signed in as \<your channel\>** in green.

The refresh token is stored in `data/token.json` (never committed — it is in `.gitignore`). The app refreshes expired access tokens automatically.

---

## How much API quota does it use?

YouTube Data API v3 gives **10,000 units per day** per Cloud project for free.

| Operation | Cost |
| --- | --- |
| `playlists.insert` (create a playlist) | 50 units |
| `playlistItems.insert` (add one video) | 50 units |
| Reads / listing items, channels | ~1–5 units per page |

So a typical 25-video playlist costs about 1,300 units, and the default quota allows roughly **190 video inserts per day**. Daily background updates only spend quota when new videos are actually added — a check with nothing new costs a few units. If you hit `quotaExceeded`, wait for the midnight Pacific reset or request a quota increase in **Google Cloud Console → APIs & Services → YouTube Data API v3 → Quotas**.

---

## Troubleshooting

| Message / symptom | Cause & fix |
| --- | --- |
| *Google OAuth client secret not found* | The JSON is missing or in the wrong folder. Redo Step 5. |
| `403 accessNotConfigured` | YouTube Data API v3 is not enabled **in the project that owns the client ID** (Step 2, watch the project selector). |
| *"This app is blocked"* / access denied | Your account is not allowed on the consent screen: add yourself under **Test users**, or set publishing status to **In production**. |
| *You don't have permission to access this resource* / `403 insufficientPermissions` | The Google account you chose has no YouTube channel, or you unticked the permission. Create a channel at youtube.com and sign in again. |
| Sign-in expires after a week | Consent screen is still in **Testing** mode. Set publishing status to **In production** (Step 3.6), sign out and in again. |
| `403 quotaExceeded` | Daily quota used up — see above. |
| `401` / *sign-in expired or revoked* | The token was revoked or expired. Click **Sign out**, then **Sign in with Google** again. |
| Want to revoke access completely | Remove the app at <https://myaccount.google.com/permissions>, delete `data/token.json` (or click **Sign out** in the app), and delete the OAuth client in Cloud Console if you no longer want the project. |
| Multiple Google accounts | Pick the right account on the consent page; the currently signed-in channel is shown in the app header. Use **Sign out** to switch. |

## What the app may do with your account

Using only the `youtube` scope, YouTube University can:

- create playlists in your account (new ones default to **unlisted**),
- add videos to and remove videos from the playlists it manages (it stores the playlist/video item IDs it created),
- read your playlists for reconciliation and updates,
- delete a YouTube playlist **only** when you explicitly choose *Delete from YouTube*.

It never uploads videos, never edits your other playlists, never deletes anything you did not ask it to delete, and never accesses your Google password or unrelated Google data.
