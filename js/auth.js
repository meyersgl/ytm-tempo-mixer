// Google sign in (Google Identity Services token flow). Used now to show the channel name;
// Export mode (Phase 5) will use the same token to create playlists.
(function () {
  const cfg = window.YTM_CONFIG;
  let tokenClient = null;
  let accessToken = null;
  const el = id => document.getElementById(id);

  function setAuthStatus(text, isError) {
    el("authStatus").textContent = text;
    el("authStatus").className = isError ? "error" : "";
  }

  window.gisLoaded = function () {
    tokenClient = google.accounts.oauth2.initTokenClient({
      client_id: cfg.googleClientId,
      scope: cfg.scopes.join(" "),
      callback: onToken,
      error_callback: err => setAuthStatus("Sign in stopped: " + (err.type || err.message), true),
    });
    el("signin").hidden = false;
    setAuthStatus("Not signed in. Live DJ works without signing in.");
  };

  async function onToken(resp) {
    if (resp.error) return setAuthStatus("Sign in failed: " + resp.error, true);
    accessToken = resp.access_token;
    window.ytmAccessToken = accessToken;
    try {
      const r = await fetch("https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true",
        { headers: { Authorization: "Bearer " + accessToken } });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error ? data.error.message : r.status);
      const s = data.items && data.items[0] && data.items[0].snippet;
      setAuthStatus(s ? "Signed in as " + s.title + "." : "Signed in, but this account has no YouTube channel.");
      el("signin").hidden = true;
      el("signout").hidden = false;
    } catch (e) {
      setAuthStatus("Could not load channel: " + e.message, true);
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("signin").addEventListener("click", () => tokenClient && tokenClient.requestAccessToken());
    el("signout").addEventListener("click", () => {
      if (accessToken) google.accounts.oauth2.revoke(accessToken, () => {});
      accessToken = null;
      window.ytmAccessToken = null;
      el("signout").hidden = true;
      el("signin").hidden = false;
      setAuthStatus("Signed out.");
    });
  });
})();
