// Cloudflare Worker: serves the app at https://ecarleton.com/stock-trades by forwarding to Cloud Run.
//
// Set up once in the Cloudflare dashboard (see README > Hosting):
//   * Workers & Pages > Create > Worker named "govt-stock-trades", paste this file, Deploy
//   * Worker > Settings > Domains & Routes > Add route: ecarleton.com/stock-trades*  (zone ecarleton.com)
//
// The app runs with Streamlit's base path set to /stock-trades (deploy/cloudrun.sh), so paths
// pass through unchanged. Streamlit's live connection is a WebSocket; fetch() passes the upgrade through.
// UPSTREAM is the address deploy/cloudrun.sh prints after the first deploy.

const UPSTREAM = "https://govt-stock-trades-542044103226.us-west1.run.app";
const BASE = "/stock-trades";

export default {
  async fetch(request) {
    const url = new URL(request.url);
    if (url.pathname === BASE) {
      return Response.redirect(`${url.origin}${BASE}/${url.search}`, 301);
    }
    if (!url.pathname.startsWith(`${BASE}/`)) {
      return new Response("Not found", { status: 404 });
    }
    const target = new URL(url.pathname + url.search, UPSTREAM);
    return fetch(new Request(target, request));
  },
};
