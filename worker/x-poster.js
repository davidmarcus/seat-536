// Seat 536 X poster: a Cloudflare Worker that holds each persona's X login and posts for it.
//
// Why a Worker: X's OAuth 2.0 gives 30 seconds to trade a login code for tokens, and its
// refresh tokens change on every use. Neither fits a GitHub workflow, so the tokens live here
// (in Workers KV) and the X client secret lives only in this Worker's secrets.
//
// Who may post: only the `social` job of .github/workflows/run.yml on main, in the `x-api`
// environment, proven by a GitHub OIDC token (no shared key is stored anywhere).
//
// Routes
//   GET  /connect/<persona>  sign in as @<persona>536 and approve; tokens are stored here
//   GET  /callback           X sends the browser back here after approval
//   GET  /status             which personas are connected (no secrets)
//   POST /post               {persona, text} with "Authorization: Bearer <GitHub OIDC token>"
//
// Bindings: KV namespace TOKENS; secrets X_CLIENT_ID, X_CLIENT_SECRET.
// Deployed by hand from the Cloudflare dashboard; this file is the source of truth.

const PERSONAS = { popularist: "popularist536", pragmatist: "pragmatist536" };
const REPO = "davidmarcus/seat-536";
const AUDIENCE = "seat536-x-poster";
const OIDC_ISSUER = "https://token.actions.githubusercontent.com";
const AUTHORIZE = "https://x.com/i/oauth2/authorize";
const TOKEN = "https://api.x.com/2/oauth2/token";
const SCOPES = "tweet.read tweet.write users.read offline.access";

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const parts = url.pathname.split("/").filter(Boolean);
    try {
      if (req.method === "GET" && parts[0] === "connect" && PERSONAS[parts[1]]) return connect(parts[1], url, env);
      if (req.method === "GET" && parts[0] === "callback") return callback(url, env);
      if (req.method === "GET" && parts[0] === "status") return status(env);
      if (req.method === "POST" && parts[0] === "post") return post(req, env);
      return text("Seat 536 X poster. See worker/x-poster.js in github.com/" + REPO, 404);
    } catch (e) {
      return json({ error: String(e && e.message || e) }, 500);
    }
  },
};

// ---- Connecting an account (once per persona) ----------------------------------------------

async function connect(persona, url, env) {
  const verifier = b64url(crypto.getRandomValues(new Uint8Array(32)));
  const state = b64url(crypto.getRandomValues(new Uint8Array(16)));
  const challenge = b64url(new Uint8Array(await crypto.subtle.digest("SHA-256", enc(verifier))));
  await env.TOKENS.put(`pkce:${state}`, JSON.stringify({ persona, verifier }), { expirationTtl: 600 });
  const q = new URLSearchParams({
    response_type: "code", client_id: env.X_CLIENT_ID, redirect_uri: redirectUri(url),
    scope: SCOPES, state, code_challenge: challenge, code_challenge_method: "S256",
  });
  return Response.redirect(`${AUTHORIZE}?${q}`, 302);
}

async function callback(url, env) {
  const state = url.searchParams.get("state"), code = url.searchParams.get("code");
  if (url.searchParams.get("error")) return page(`X said: ${esc(url.searchParams.get("error"))}. Nothing was connected.`, 400);
  const saved = state && await env.TOKENS.get(`pkce:${state}`, "json");
  if (!saved || !code) return page("This link expired or was already used. Start again from /connect/&lt;persona&gt;.", 400);
  await env.TOKENS.delete(`pkce:${state}`);
  const tok = await tokenRequest(env, {
    grant_type: "authorization_code", code, redirect_uri: redirectUri(url), code_verifier: saved.verifier,
  });
  // Make sure the right account approved, so a persona can never post from someone else's account.
  const me = await (await fetch("https://api.x.com/2/users/me", { headers: { Authorization: `Bearer ${tok.access_token}` } })).json();
  const handle = me && me.data && me.data.username;
  const want = PERSONAS[saved.persona];
  if (!handle || handle.toLowerCase() !== want) {
    return page(`You approved as @${esc(handle || "?")}, but this link is for @${want}. Sign in as @${want} and try again.`, 400);
  }
  await store(env, saved.persona, tok);
  return page(`Connected @${esc(handle)}. Seat 536 can now post its votes from this account.`);
}

async function status(env) {
  const out = {};
  for (const p of Object.keys(PERSONAS)) out[p] = !!(await env.TOKENS.get(`rt:${p}`));
  return json(out);
}

// ---- Posting -----------------------------------------------------------------------------

async function post(req, env) {
  const claims = await verifyGitHub(req.headers.get("Authorization") || "");
  if (!claims) return json({ error: "not allowed" }, 403);
  const body = await req.json();
  if (!PERSONAS[body.persona] || typeof body.text !== "string" || !body.text.trim() || body.text.length > 1000) {
    return json({ error: "bad request" }, 400);
  }
  const token = await accessToken(env, body.persona);
  if (!token) return json({ error: `@${PERSONAS[body.persona]} is not connected` }, 409);
  const r = await fetch("https://api.x.com/2/tweets", {
    method: "POST", headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({ text: body.text }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) return json({ error: `X API ${r.status}`, detail: data }, 502);
  return json({ id: data.data && data.data.id, run: claims.run_id });
}

async function accessToken(env, persona) {
  const cached = await env.TOKENS.get(`at:${persona}`, "json");
  if (cached && cached.exp > Date.now() + 120000) return cached.token;
  const refresh = await env.TOKENS.get(`rt:${persona}`);
  if (!refresh) return null;
  const tok = await tokenRequest(env, { grant_type: "refresh_token", refresh_token: refresh });
  await store(env, persona, tok);   // X replaces the refresh token on every use: save the new one now
  return tok.access_token;
}

async function store(env, persona, tok) {
  if (!tok.refresh_token) throw new Error("X returned no refresh token (offline.access missing?)");
  await env.TOKENS.put(`rt:${persona}`, tok.refresh_token);
  await env.TOKENS.put(`at:${persona}`, JSON.stringify({
    token: tok.access_token, exp: Date.now() + (tok.expires_in || 7200) * 1000,
  }));
}

async function tokenRequest(env, params) {
  const r = await fetch(TOKEN, {
    method: "POST",
    headers: {
      "Content-Type": "application/x-www-form-urlencoded",
      Authorization: "Basic " + btoa(`${env.X_CLIENT_ID}:${env.X_CLIENT_SECRET}`),
    },
    body: new URLSearchParams(params),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(`X token request failed (${r.status}): ${data.error_description || data.error || ""}`);
  return data;
}

// ---- GitHub OIDC -------------------------------------------------------------------------

async function verifyGitHub(header) {
  const m = header.match(/^Bearer (.+)$/);
  if (!m) return null;
  const [h, p, s] = m[1].split(".");
  if (!s) return null;
  const head = JSON.parse(dec(b64urlDecode(h)));
  const claims = JSON.parse(dec(b64urlDecode(p)));
  if (head.alg !== "RS256") return null;
  const jwks = await (await fetch(`${OIDC_ISSUER}/.well-known/jwks`, { cf: { cacheTtl: 3600 } })).json();
  const jwk = jwks.keys.find((k) => k.kid === head.kid);
  if (!jwk) return null;
  const key = await crypto.subtle.importKey("jwk", jwk, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
  const ok = await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, b64urlDecode(s), enc(`${h}.${p}`));
  const now = Date.now() / 1000;
  if (!ok || claims.iss !== OIDC_ISSUER || claims.aud !== AUDIENCE || claims.exp < now || claims.nbf > now + 60) return null;
  // Only the social job on main, in the x-api environment, of this repository's run.yml.
  if (claims.repository !== REPO || claims.ref !== "refs/heads/main" || claims.environment !== "x-api") return null;
  if (!String(claims.job_workflow_ref || "").startsWith(`${REPO}/.github/workflows/run.yml@`)) return null;
  return claims;
}

// ---- Helpers -----------------------------------------------------------------------------

function redirectUri(url) { return `${url.origin}/callback`; }
function esc(s) { return String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`); }
function enc(s) { return new TextEncoder().encode(s); }
function dec(b) { return new TextDecoder().decode(b); }
function b64url(bytes) { return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""); }
function b64urlDecode(s) {
  const bin = atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4));
  return Uint8Array.from(bin, (c) => c.charCodeAt(0));
}
function json(obj, status = 200) { return new Response(JSON.stringify(obj), { status, headers: { "Content-Type": "application/json" } }); }
function text(s, status = 200) { return new Response(s, { status, headers: { "Content-Type": "text/plain" } }); }
function page(msg, status = 200) {
  return new Response(`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">` +
    `<title>Seat 536 X poster</title><body style="font:18px system-ui;max-width:560px;margin:15vh auto;padding:0 20px">` +
    `<p>${msg}</p></body>`, { status, headers: { "Content-Type": "text/html; charset=utf-8" } });
}
