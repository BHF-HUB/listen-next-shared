# Listen Next (shared)

A website friends can use with their own Goodreads lists, with no GitHub needed on their end. They:

1. open the link,
2. upload their Goodreads export,
3. see, for every book on their Want to Read shelf: **Libby** (borrow now or waitlist), **Hoopla**, the **Audible listener rating**, and a link to their library's catalog for print copies.

Their list is saved in their own browser on that device. The export file is read on their device too. Only titles and authors are sent to the server, so ratings, reviews and private notes never leave the device.

---

## Setting it up (you, once, about 20 minutes)

### 1. Put these files on GitHub
1. On GitHub, click **+ → New repository**. Name it `listen-next-shared`, keep it **Public**, and click **Create repository**.
2. Click **uploading an existing file**, drag in **all the files from this folder**, and click **Commit changes**. Every file sits at the top level, so there are no folders to worry about.

### 2. Host it on Render (free)
1. Go to [render.com](https://render.com) and click **Get Started**. Sign up with your GitHub account.
2. In the Render dashboard, click **New → Blueprint**.
3. Connect your GitHub account if asked, then pick the **listen-next-shared** repo.
4. Render reads the `render.yaml` file and shows one free web service called **listen-next**. Click **Apply** or **Deploy Blueprint**.
5. Wait for the deploy to show **Live**, usually 2–4 minutes. Your site's address is at the top of the service page, something like `https://listen-next.onrender.com` (Render may add a few extra characters).

Open that link, upload your own export, and check that it works before sharing it.

### 3. Share it
Send friends the link along with these instructions:

> 1. On a computer, go to Goodreads → My Books → **Import and export** → **Export Library**, then download the file.
> 2. Open the link, choose the file, and you're done.
> 3. To use it on your phone too: on the computer, tap ⚙ → **Send my list to my phone**, then scan the QR code with your phone's camera. Your list and settings appear on the phone. On the phone, add the page to your home screen: in Safari, Share → Add to Home Screen; in Chrome, ⋮ → Add to Home screen.

---

## Good to know

- **The first visit after a quiet spell takes about a minute.** Render's free hosting puts the site to sleep after 15 minutes without visitors. The page shows "Waking up the server…" and then carries on.
- **Availability is checked when the page is opened**, and rechecked when it's been more than 3 hours, or when you tap **↻**. There are no automatic background checks or notifications. That's the trade-off for not needing accounts.
- **Settings (⚙)** let each person set their own Libby library (`minuteman` by default, up to three), set their library catalog for print books (`westwood.minlib.net` by default), upload a newer export, or remove their list from the device.
- **Sending a list to another device** (⚙ → Send my list to my phone) holds that list of titles and authors on the server under a random 6-character code for 30 minutes, then deletes it. If the server goes to sleep or restarts before the phone picks it up, just make a new code.
- **Every lookup is cached on the server for a while**, about 30 minutes for Libby and 3 days for Hoopla and Audible. Friends with overlapping lists share lookups, which keeps traffic to Libby, Hoopla and Audible low. Each visitor is also limited to 1,500 book checks an hour.
- **These are unofficial data sources.** Libby, Hoopla and Audible don't offer official access for apps like this. Any of them could change or block it, and the more people use the site, the more likely that is. If Hoopla stops working, books show a "Search Hoopla ↗" link instead.
- **Updating the site:** edit a file on GitHub and commit. Render redeploys automatically within a few minutes.

## Files
```
app.py                ← the web server (Flask)
lookups.py            ← Libby, Hoopla and Audible lookups + cache
index.html            ← the page your friends use
manifest.webmanifest, icon*.png, icon.svg  ← home-screen icon
render.yaml           ← tells Render how to run it (free plan)
requirements.txt      ← Python packages
test_app.py           ← offline tests: python -m unittest test_app
```
