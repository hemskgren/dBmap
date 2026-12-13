# Regional installation security

The deployment wrapper creates `deployments/regional/sp-security.json` when that file is absent. It starts from `deploy/regional/sp-security.json` and adds one outbound credential for each Local installation enabled in the repository-root `.env`. A disabled Local installation is not included. The wrapper reads an enabled Local environment file only to obtain `DBMAP_HUB_ID`. It does not read Regional's environment file to build the document, and a Local installation does not read Regional's environment file.

Creation happens when a Regional command is run through `scripts/dbmap-compose.sh`, before Compose starts. Required inputs are checked first: the generic file must be readable, and every enabled Local installation must have its environment file and a Hub ID that can be used as an outbound credential. If any of those inputs is missing, the wrapper stops and does not create the file.

Each outbound credential is:

| Field | Value |
| --- | --- |
| id | `regional.outbound.<hub-id>` |
| principal_id | `<hub-id>` |
| generation | `1` |
| epoch | `<hub-id>-api-1` |
| secret_env | Hub ID uppercased, hyphens replaced by underscores, then `_API_TOKEN` |
| purpose | `peer API client` |
| method | `bearer` |
| direction | `outbound` |
| optional | `true` |

The file names environment variables. It does not contain secret values. This path is ignored by Git.

## Peer environment variables

Set `<HUB_ID>_API_URL` and `<HUB_ID>_API_TOKEN` in `deployments/regional/.env` for each enabled Local Hub that should receive callbacks. For Hub ID `hub-a` the names are `HUB_A_API_URL` and `HUB_A_API_TOKEN`. The token is the same value as that Hub's `DBMAP_REGIONAL_TOKEN`. Leave the token unset until the Hub accepts callbacks. An empty variable stays `absent`.

The URL is not part of the security file. Regional's Local Hub client reads both variables from its own environment. The Local security file remains `deploy/local/sp-security.json`. Its optional peer credentials read `DBMAP_REGIONAL_TOKEN` and `DBMAP_REGIONAL_HUB_TOKEN` from the Local environment.

## Existing file and regeneration

When `deployments/regional/sp-security.json` already exists, the wrapper compares the parsed JSON with the generated document and does not write. Key order and indentation are ignored. A match is reported in one line. A difference lists added credential ids, removed credential ids, and changed identifier fields. Environment values are not printed.

To regenerate, remove `deployments/regional/sp-security.json` and run:

```sh
./scripts/dbmap-compose.sh regional check
```

Recreate the Regional Hub container after the file or a peer token changes so the running process loads the new configuration. Leave the file in place when the running Hub should keep the current credentials.
