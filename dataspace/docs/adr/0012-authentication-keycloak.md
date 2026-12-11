# 0012: Authentication with Keycloak

Supersedes the user decision of 2026-11-19 that no component authenticates ("online only during presentations").
The data space should be able to stay online, and pilots will later get their own accounts
([design](../../../docs/superpowers/specs/2026-12-09-pilot-catalogs-and-auth-design.md)).

A Keycloak 26 service (`auth`) joins the Compose project, with realm `dataspace` imported from
`dataspace/auth/realm.json` on its first start only. Secrets and passwords come from `dataspace/.env`
(`${VAR:?}` guards: Compose refuses to run without them). The issuer in every token is
`${AUTH_PUBLIC_URL}/realms/dataspace`; components fetch the signing keys from `AUTH_JWKS_URL`.
There is no switch that turns authentication off.

- **Roles and audiences.** Realm roles `user` and `admin`; token audiences `dataspace-connector` and
  `dataspace-catalog`. A token for one is refused by the other. Group `pilots` exists for the follow-up work.
- **Connector.** `MCPServer` gets a `token_verifier` (`connector/auth.py`) and `AuthSettings`, so it serves OAuth
  protected-resource metadata and answers 401 with a `WWW-Authenticate` challenge. A valid token needs the audience
  and the `user` role. MCP clients register themselves through Keycloak's anonymous dynamic client registration,
  limited by a Trusted Hosts policy (claude.ai, claude.com, chatgpt.com, openai.com, github.com, localhost and
  `AUTH_TRUSTED_HOST`) and Max Clients (200, shared by every anonymous registrant: it can be used up, fine for a
  demo). Allowed Protocol Mapper Types (Keycloak's default list) and Allowed Client Scopes (realm defaults only) stop
  a registrant from adding a role or audience mapper. The realm's default role does not contain `user`, so a client
  registered without an account (client credentials) gets no token the connector accepts; accounts get `user`
  explicitly. `POST /demo/replay` needs the same token.
- **Catalog.** Writes (`POST`/`PUT`/`DELETE /datasets`) need audience
  `dataspace-catalog` and role `admin`. Reads and `/health` stay open. The vochub's ingestion stays unauthenticated
  and private.
- **Viewer.** An `oauth2-proxy` container (client `viewer`, confidential) fronts it and is the only published
  part; the viewer replays with the user's token. Any signed-in account sees every page.
- **Seeder.** Client `seeder` (client credentials, roles `admin` and `user`, both audiences) for `seed.py` and the
  end-to-end test; `make` reads its secret from `dataspace/.env`.
- **Presets.** Accounts `admin` and `user`, passwords from `PRESET_ADMIN_PASSWORD` and `PRESET_USER_PASSWORD`. No
  sign-up, e-mail or password reset; more accounts are made in the Keycloak console and are lost by
  `make -C dataspace reset-auth`, which re-imports the realm.

Deviations from the design: its `realm.example.env` template became the variable table in `dataspace/README.md`
and the `:?` messages in Compose; `AuthSettings` gets no `required_scopes`: the audience and `user` role checks do that
job. The viewer's oauth2-proxy takes the user from
`preferred_username`, so accounts without a verified e-mail can log in.

Keycloak down: the connector and catalog still start and open endpoints work. A protected catalog call answers 503;
the connector answers 401, because the SDK has no 503 path for verifiers (clients may retry the login).

Shortcuts: Keycloak uses its single-node H2 database (`KC_DB: dev-file`); move to Postgres before real pilot use.
Tokens last 5 minutes and the viewer refreshes them.

Open: Claude Code was not logged in during the writing of this ADR, and Claude.ai and ChatGPT were not tried against
the server. If a client's registration is refused, adjust the Trusted Hosts policy in `realm.json` and note it here.
