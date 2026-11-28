# Installing Sonara and listening offline

Sonara's web app can be installed like an app and can keep music on the device for offline listening. Both depend on what the browser supports. This page describes the actual behaviour and the limits.

## Requirements

- **A secure address.** Service workers, Cache Storage and installing all need HTTPS. The one exception is `localhost`.
  - On a plain `http://192.168.x.x` address, the app works normally but can't be installed.
  - It also can't keep music offline. The "Available offline" switch is shown as unavailable, with that reason.
- **The server switch.** An administrator controls offline downloads with `audio.offline_downloads` (Settings → Server → Audio). When it is off, the offline controls aren't shown.

## Installing

| Browser | How |
|---------|-----|
| Chrome, Edge, Brave, Opera (desktop and Android) | "Install app" in the account menu, or the browser's install button in the address bar. |
| Safari on iPhone and iPad | No install prompt. "Add to Home Screen" in the account menu explains the steps: Share → Add to Home Screen. |
| Safari on macOS 14+ | File → Add to Dock. Sonara doesn't show an entry for this. |
| Firefox | Firefox on Android can add the site to the home screen from its menu. Firefox on desktop doesn't install web apps, so Sonara shows nothing there. |

The installed app opens Sonara in its own window, with shortcuts to Search and Your Library.

**Updates.** When a new version of the web app is deployed, the open app shows "A new version of Sonara is available" with a Reload button. Nothing reloads by itself.

## What the service worker stores

- **Hashed build files** (`/_next/static/…`) and the app icons, cached on first use. Their names change with every build, so a cached copy can't be stale.
- **Pages,** network first. The last copy of each page is kept so the app can start without a connection.
- **Never:** API responses (your library, playlists, statistics…), sign-in and account endpoints, and the Sonara Connect socket.
- **Offline music.** The only API data kept is what you choose to save:
  - audio, in Cache Storage (`sonara-offline-v1`);
  - track details, in IndexedDB (`sonara-offline`), so saved music can be listed and played without the server;
  - the artwork of saved tracks.

## Listening offline

1. **Save music.** Turn on **Available offline** on an album, a playlist or Liked Songs.
   - Tracks download one at a time at the **Offline quality** chosen in Settings → Playback (default: Standard). The chosen quality applies to this device only.
   - Sonara asks the browser to keep the files under storage pressure (`navigator.storage.persist()`). The browser may refuse.
2. **Keep it up to date.** Saved playlists, albums and Liked Songs sync when you open them and when the connection comes back: new tracks are downloaded, and removed ones are deleted unless another saved item still uses them.
3. **While offline:**
   - A banner says you're offline.
   - Saved tracks play. The service worker answers the player's range requests from the saved file.
   - Tracks that aren't saved are shown as unavailable, with the reason.
   - Opening the app with no connection shows the saved music and the player instead of the library.
4. **Manage storage.** Settings → Playback → Offline listening shows the space used, each saved item's size, Remove for each item, and Remove all.
5. **Sign-out.** Signing out deletes all offline music and track details on that device. So does another person signing in on the same browser.

When an account has content restrictions, tracks hidden from it can't be downloaded. They are skipped and counted in a message.

## Browser limitations

- **iPhone and iPad (Safari and Home Screen apps):**
  - Audio stops a short while after the app leaves the screen or the phone locks.
  - Lock-screen controls work while audio is playing.
  - In Safari tabs, WebKit deletes a site's stored data, offline music included, after seven days without a visit. Home Screen apps are exempt from that rule, but iOS can still remove their data when the device runs low on space.
  - The storage quota is roughly up to 60 % of free disk space for Home Screen apps, and less in Safari tabs.
- **Android (Chrome):**
  - Background playback and lock-screen controls work through the Media Session API.
  - Storage is kept under pressure only when `persist()` was granted. Chrome grants it more readily to installed apps.
- **Desktop browsers:** quotas are large (a share of free disk space). Offline music survives unless you clear site data.
- **Firefox:** offline listening works (service worker and Cache Storage are supported). Firefox asks before allowing persistent storage, and private windows don't keep anything.
- **Private or incognito windows** discard everything when closed.

Sonara checks `navigator.storage.estimate()` before each download and stops with a "not enough storage" message near the quota. Browsers can still evict data on their own terms; when that happens, the switch shows fewer saved tracks than the item has.
