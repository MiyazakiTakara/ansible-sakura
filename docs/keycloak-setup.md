# Keycloak sign-in for Sakura Reports (issue #41, stage 6)

This guide sets up the Keycloak client and role that the Sakura Reports
viewer uses for "Sign in with Keycloak SSO". It is written for the Keycloak
administration console (Keycloak 24 or newer). Nothing in this repository
configures Keycloak; an administrator does it once, by hand, per realm.

The examples use `https://reports.example.edu` for the viewer's `public_url`
and `https://sso.example.edu/realms/example` for the realm. Replace both.

## What the viewer expects

| Item | Value |
|---|---|
| Protocol | OpenID Connect, Authorization Code flow with PKCE `S256` |
| Client | `sakura-reports`, confidential (client ID and secret, `client_secret_basic`) |
| Redirect URI | exactly `<public_url>/auth/oidc/callback` |
| Scope requested | `openid` (no `offline_access`) |
| Required role | client role `sakura-reports-viewer` of the `sakura-reports` client |
| Where the role is read | the ID token claim `resource_access.sakura-reports.roles` |
| Re-check | every 5 minutes by default (`oidc.recheck_minutes`, 1 to 60), with the refresh token |

The viewer accepts only asymmetric signatures (RS, PS and ES algorithms),
which is what Keycloak uses by default.

## 1. Create the client

In the realm, open **Clients**, then **Create client**.

1. **General settings**
   - Client type: `OpenID Connect`
   - Client ID: `sakura-reports`
   - Name: `Sakura Reports` (shown on the Keycloak sign-in page)
2. **Capability config**
   - Client authentication: **On** (a confidential client)
   - Authorization: Off
   - Authentication flow: tick **Standard flow** only. Leave Direct access
     grants, Implicit flow, Service accounts, OAuth 2.0 Device Authorization
     Grant and OIDC CIBA Grant off.
3. **Login settings**
   - Root URL: `https://reports.example.edu`
   - Home URL: `https://reports.example.edu/reports`
   - Valid redirect URIs: `https://reports.example.edu/auth/oidc/callback`.
     Enter it exactly, with no `*` and no second entry.
   - Valid post logout redirect URIs: leave empty
   - Web origins: leave empty (the viewer calls Keycloak from the server
     only, so no CORS is needed)

Save. Then, on the client's **Advanced** tab, under **Advanced settings**,
set **Proof Key for Code Exchange Code Challenge Method** to `S256` and save.
Keycloak then refuses an authorization request without a PKCE `S256`
challenge.

## 2. Create the role

On the client, open **Roles**, then **Create role**:

- Role name: `sakura-reports-viewer`
- Description: `May read published Sakura reports`

This is a client role. A realm role with the same name, or a role of
another client, is not accepted by the viewer.

## 3. Put the client roles in the ID token

By default Keycloak adds client roles to the access token only. The viewer
reads the ID token, so add a mapper on the client's dedicated scope:

1. On the client, open **Client scopes**, then `sakura-reports-dedicated`.
2. **Configure a new mapper** (or **Add mapper**, **By configuration**), and
   choose **User Client Role**.
3. Set:
   - Name: `sakura-reports roles in ID token`
   - Client ID: `sakura-reports`
   - Token Claim Name: `resource_access.${client_id}.roles`
   - Claim JSON Type: `String`
   - Multivalued: On
   - Add to ID token: **On**
   - Add to access token: On
   - Add to userinfo: Off
4. Save.

To check it, use the client's **Client scopes** tab, **Evaluate**: choose a
user who holds the role and open **Generated ID token**. It must contain:

```json
"resource_access": { "sakura-reports": { "roles": ["sakura-reports-viewer"] } }
```

## 4. Grant access

Prefer a group, so access is managed in one place:

1. **Groups**, **Create group**, for example `sakura-reports-viewers`.
2. Open the group, **Role mapping**, **Assign role**, filter by clients, and
   pick `sakura-reports sakura-reports-viewer`.
3. Add the people who may read reports to the group.

A user signed in without the role sees "Your SSO account has no access to
Sakura Reports" and gets no session.

## 5. Store the client secret on the viewer host

On the client's **Credentials** tab, keep Client Authenticator at
**Client Id and Secret**, and copy the secret.

The viewer reads the secret from its own file at start. It must not be put
in the configuration file, in the repository, in Ansible variables or on a
command line. The file must:

- be a regular file (not a link), owned by root or by the viewer's service
  account;
- have no group or other permissions (`0600` or `0400`);
- hold the secret on one line (16 to 512 printable characters, no spaces).

One way to write it without leaving the secret in the shell history:

```sh
sudo install -d -m 0750 -o root -g sakura-reports /etc/sakura-reports
sudo sh -c 'umask 077; cat > /etc/sakura-reports/oidc-client-secret'
# paste the secret, press Enter, then Ctrl-D
sudo chown sakura-reports /etc/sakura-reports/oidc-client-secret
```

If the file is missing, readable by others, or malformed, the viewer does not
start. The error names the problem, never the secret.

To change the secret: **Regenerate** on the Credentials tab, write the new
value to the file, and restart the viewer. Sign-ins started before the
restart fail once and work when tried again.

## 6. Configure the viewer

In the viewer's configuration file:

```toml
public_url = "https://reports.example.edu"

[auth]
methods = ["local", "oidc"]   # or ["oidc"] for Keycloak only, ["local"] for local accounts only

[oidc]
issuer = "https://sso.example.edu/realms/example"
client_id = "sakura-reports"                                   # default
client_secret_file = "/etc/sakura-reports/oidc-client-secret"  # default
required_role = "sakura-reports-viewer"                        # default
recheck_minutes = 5                                            # default, 1 to 60
# ca_file = "/etc/ssl/certs/ca-certificates.crt"               # only for a private CA
```

- `issuer` must be exactly the `issuer` value Keycloak publishes at
  `<issuer>/.well-known/openid-configuration`: `https`, the host name Keycloak
  is configured with (its `hostname` option), `/realms/<name>`, and no
  trailing slash. Check it from the viewer host:
  `curl -s https://sso.example.edu/realms/example/.well-known/openid-configuration`.
- Every endpoint in that document must use the same scheme, host and port as
  the issuer. The viewer does not follow HTTP redirects to reach Keycloak.
- `ca_file` is needed only when Keycloak's certificate is signed by a CA the
  system does not trust.
- With `oidc` in `methods`, the `[oidc]` section is required. Without it, the
  section is refused, so a stray section cannot be left behind unnoticed.

The viewer contacts Keycloak only when someone signs in with Keycloak and
for the re-checks. It starts, and local accounts work, while Keycloak is
unreachable.

## Sessions and sign-out

- A Keycloak sign-in creates the same viewer session as a local sign-in:
  the same cookie, idle limit and maximum lifetime (`[sessions]`).
- Every `recheck_minutes` the next request uses the refresh token. Keycloak
  answers with new tokens, and the viewer checks the new ID token like the
  first one (signature, issuer, audience, expiry, the same `sub`) and the
  role again. So:
  - removing the role, or the user from the group, ends access at the next
    check, at most `recheck_minutes` later;
  - disabling or deleting the Keycloak user, or ending the user's Keycloak
    sessions (**Users**, the user, **Sessions**, **Sign out**), also ends it
    at the next check;
  - if the check cannot be completed (Keycloak unreachable, an invalid
    answer), the session ends at once ("SSO sign-in could not be
    completed"). Local sessions are not affected.
- The realm's **SSO Session Idle** (Realm settings, Sessions; 30 minutes by
  default) must be longer than `recheck_minutes`. A viewer session that is
  idle in the viewer for longer than SSO Session Idle but shorter than the
  viewer's own idle limit ends at its next check, because Keycloak has ended
  its session.
- If **Revoke Refresh Token** is on in the realm, each check gets a new
  refresh token and the old one stops working. The viewer stores the new one
  and makes only one check at a time per session, so this setting is
  supported.
- **Sign out** in the viewer ends the viewer session only. The Keycloak
  session stays, so "Sign in with Keycloak SSO" on the same browser may sign
  in again without asking for a password, and other applications that use
  the same Keycloak session stay signed in. To end the Keycloak session,
  sign out in Keycloak (the account console, or an administrator in the
  user's **Sessions**). The viewer does not use Keycloak's logout endpoint
  in this stage.

## Keys and signing algorithm

- The viewer reads the realm's signing keys from the published JWKS. It keeps
  them for 5 minutes, and a token signed with a key it has not seen makes it
  fetch the set again (at most once every 30 seconds).
- For a key rotation, add the new key provider with a higher priority and
  keep the old key **passive** (not disabled) until the tokens it signed
  have expired. Keycloak publishes a passive key in the JWKS, so sessions
  keep working through the change.
- A key removed from the JWKS is refused within 5 minutes.
- Keep the realm's default signature algorithm at RS256 (or another RS, PS
  or ES algorithm). HS256 and `none` are always refused.

## Identities

A Keycloak user is never linked to a local account: not by user name, not
by e-mail, not by anything else. A Keycloak user named `alice` and a local
account named `alice` are two different people to the viewer. Disabling one
does not affect the other. The sign-in log records the method of every
sign-in (`local` or `oidc`).

The name shown in the viewer is Keycloak's `preferred_username` when it is
1 to 64 plain characters; otherwise a neutral `sso-` name derived from the
user's ID is shown. The viewer stores no e-mail address or other profile
data.

## Troubleshooting

| What the user sees | What to check |
|---|---|
| "Your SSO account has no access to Sakura Reports" | The user lacks the client role, or the ID token mapper (step 3) is missing. Use **Evaluate** to check the ID token. |
| "SSO sign-in could not be completed" at once | The viewer cannot reach Keycloak, the issuer differs from the discovery document, the certificate is not trusted (`ca_file`), or the redirect URI in Keycloak does not match `public_url` exactly. |
| "SSO sign-in could not be completed" after returning from Keycloak | The sign-in took more than 10 minutes, was finished in another browser, the page was reloaded, or the token failed a check (wrong audience, clock skew of more than 30 seconds, wrong client secret). |
| Keycloak shows "Invalid parameter: redirect_uri" | Valid redirect URIs (step 1) must be exactly `<public_url>/auth/oidc/callback`. |
| Signed out after a few minutes | The role or the Keycloak session ended, or Keycloak was unreachable at the re-check. The sign-in log shows `no_role`, `revoked` or `sso_failed`. |
