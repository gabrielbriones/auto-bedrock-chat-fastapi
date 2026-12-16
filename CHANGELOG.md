# CHANGELOG

<!-- version list -->

## v5.0.0 (2026-12-16)

### Bug Fixes

- **chat-ui**: Address review on built-in slash commands
  ([`a0843d9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a0843d95e35fba2e35de9da01196fb7746525400))

- **chat-ui**: Address review on slash-command autocomplete
  ([`532933a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/532933a6f0e379608a6b2d3ee50a10359d9562ac))

- **chat-ui**: Drop backdrop blur from drawer overlay
  ([`4d23cdc`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4d23cdc49124ea3099fc673d15b5d04d1168ec17))

- **chat-ui**: Run a skill deep link only in the conversation its URL names
  ([`982db2d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/982db2db143e464a3b2b17dea297ee962c0d4ba4))

- **config**: Harden multi-provider handling after PR review
  ([`ee46d96`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ee46d96415a4f9d936f8690e8120b5b80d5f38d7))

- **config**: Reject removed providers override and harden Postgres column rename
  ([`9bee043`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9bee043ed3a1f607fcc2076515990a496908e28b))

- **providers**: Address PR review on the OpenAI-compatible adapter
  ([`5e1e8b1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5e1e8b1f91f9ca5549ce1efa0f90ab39fed96731))

- **providers**: Address review feedback on provider selection
  ([`a4f4c46`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a4f4c46d888e51fbc8b0e098a37fa02c9b361022))

- **providers**: Price OpenAI snapshot answers, ignore an empty model family, read Responses API
  stop reasons
  ([`1882688`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/18826889a17687bd27daca03921803814fc0e3b3))

- **providers**: Record normalized usage in ledger and bind Bedrock embedding model
  ([`e6a443b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e6a443b245679175b2df8a23a9a016c41ac899e0))

- **skills**: Address copilot review on load_skill runtime
  ([`680fed4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/680fed433956094761f0c9f18b9ce3e881beb9ea))

- **skills**: Address review on slash commands
  ([`ba20293`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ba2029392e27794561156b6fbbd497361d797ed1))

- **skills**: Address review on the skill dashboard
  ([`05fed3f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/05fed3fac49411b0f2d3368b70cfe8742c0ec76a))

- **skills**: Keep slash-command announcements inside the turn reservation
  ([`a5cc16c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a5cc16c1f6d11786fe3e2792e7b62bde2505d0bf))

- **skills**: Read SQLite rows back before committing and fix docs examples
  ([`f48213f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f48213f5fbbdcde56adb6bba5ff65cdaea8ff464))

- **skills**: Share one batch budget across internal tool results
  ([`9800a99`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9800a9975bd2ecf2ffeb112c5a978201cb2f61f6))

- **skills**: Use record option values when seeding preset select variables
  ([`17e040f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/17e040f372dfbc5b6487188dd2bf24ee5677b421))

- **usage**: Address review findings on turn usage accounting (XMGPLAT-11865)
  ([`f625eac`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f625eac63bebbfc726ed6ba131d1395a23071d4d))

- **usage**: Annotate the synthesis usage scope as an async generator (XMGPLAT-11865)
  ([`5457213`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/54572136ac282c890b9ecdc01c5060611edb0d3c))

- **usage**: Keep final usage outside the checkpoint and leave aggregate turns unpriced
  (XMGPLAT-11865)
  ([`8a0a89a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8a0a89a95a7fe67feab9f5426c3a3de799c7744c))

- **usage**: Migrate token_usage_events tables missing cache_write_1h_tokens (XMGPLAT-11865)
  ([`6e4a112`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6e4a112922be3381704bff4723a3f4f7ab0477bf))

- **usage**: Resolve provider_id via registry when persisting turn usage
  ([`0388a10`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0388a108bdb97dd45fd8ada75daa350383c514dd))

- **usage**: Settle activity-less answers and derive context from the latest answer
  ([`ebc3b08`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ebc3b08dd9ce6e2e67bf58477a1408d6da7c215c))

- **websocket**: Address review feedback on parallel replies
  ([`9c0b8b4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9c0b8b4d96bd555fe037de53d609144022e79add))

- **websocket**: Cap parallel replies by running replies per user, not per tab
  ([`0cbf967`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0cbf967a98e42ffea24686ba3b069dedf92a3b9a))

- **websocket**: Serialize sends per socket and cover mid-turn conversation switches
  ([`1991f96`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1991f96aa2c4ea3844175fed16b12b6c019098e3))

### Chores

- **deps**: Sync requirements.txt from poetry.lock
  ([`8ee5889`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8ee5889c975b3bcc966ab117cafc4e47973289c8))

- **deps**: Sync requirements.txt from poetry.lock
  ([`952c641`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/952c64171008ad2120d5b951c691c95be645af49))

- **deps**: Sync requirements.txt from poetry.lock
  ([`50425b8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/50425b823be982281663edbe046e17bd43c14e28))

- **deps**: Sync requirements.txt from poetry.lock
  ([`2fb4f21`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2fb4f214cb8fccdc94ae70e3b9838e33eaba52ff))

- **deps**: Sync requirements.txt from poetry.lock
  ([`6b2bef9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6b2bef92bb5df8921b83c40371b3c3bee3e6ae28))

- **deps**: Update python-minor-patch
  ([`0a3a0cb`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0a3a0cb464989ff0193942f4d1e393a0f08f1a93))

- **deps**: Update python-minor-patch
  ([`eff77f1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/eff77f1567f83861e5824732c37b3a57e2233a36))

- **deps**: Update python-minor-patch
  ([`b6ac782`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b6ac7829ee7f53fb9821345ed2a6e81993b24b2a))

- **deps**: Update python-minor-patch
  ([`042d905`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/042d905aa743f6db87bb9ef9d8db113701db3cac))

- **deps**: Update python-minor-patch
  ([`45424f8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/45424f8c16512dd57eeddc7bef01e83cdc8ee6e6))

- **usage**: Drop ticket references and comments that restate the code
  ([`f715929`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f7159299cc7a4bacbe1132df7600c0721f51ad25))

### Code Style

- Fix black lint errors
  ([`96db531`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/96db531d81958c8bf58b8412c26a5b727f84b87b))

- Remove unnecessary comments
  ([`9a4c42a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9a4c42af89112d8e64be38ab5fbadc2b9cb6aeca))

- **skills**: Drop redundant annotation quotes
  ([`f9d34eb`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f9d34eb5d1502b3481977e39dac23402e63df221))

### Features

- **chat-ui**: Add /clear and /help composer commands
  ([`f894806`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f894806c55013e888bb2130a56ff3f96e674eccf))

- **chat-ui**: Add provider selector and local_inference providers
  ([`64627b5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/64627b5b85d1aa25c85a521450579a00f88d92d2))

- **chat-ui**: Fill slash-command parameters in fields instead of key=value
  ([`2270221`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/22702218ddfcf01a6158ff0244256320b4146625))

- **chat-ui**: Render slash-command parameters inline in the composer
  ([`a9c8d87`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a9c8d8703efa63e503ba21f8e42dd9f54e3522a3))

- **chat-ui**: Skill deep links, refused-command recovery and preset hiding for slash commands
  ([`822f10a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/822f10afce9a8620043697182e87f111084ef6e1))

- **chat-ui**: Slash-command menu with skill autocomplete in the composer
  ([`abdeb69`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/abdeb693c9bb805598c2e5f5fdc2f53383c06ec1))

- **config**: Configure LLM providers from a provider list, replacing AWS_* settings
  ([`7786551`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7786551bead4b1842e83e104cf59f9d88523a4cd))

- **providers**: Add OpenAI-compatible provider adapter with inline model catalog
  ([`edcdfcd`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/edcdfcd561231d797c4a1565b81ff5b40e4cb0aa))

- **providers**: Add packaged OpenAI model catalog, OpenAI pricing and a model_catalog WebSocket
  message
  ([`70c305f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/70c305f69c014628c8a1d4f4a4c4e569e2cff12f))

- **providers**: Add provider selection to dynamic overrides
  ([`9a94d7a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9a94d7ab82ba5db62b852a7cea373c5f6efffc11))

- **providers**: Add provider-neutral model profiles
  ([`c7fd16a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c7fd16aad6deae10c0779a507b1114b7aabaf2f7))

- **providers**: Add provider-neutral model reference and adapter layer
  ([`276bc7b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/276bc7b8d1ae8a0de26e975c9e859ffbac43e98b))

- **providers**: Persist provider preference and record provider_id in usage and feedback
  ([`41b0190`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/41b019069f23ea2fb94fb7cd6a9d855f10744a4b))

- **skills**: Add admin-managed skill store, admin API and user catalog
  ([`563ecc1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/563ecc12fffef1e97655ea8c6fcc39e5136b74f1))

- **skills**: Add load_skill tool, skill catalog prompt and parameter rendering
  ([`4c32498`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4c32498bb127d7d9a6af28fafb0ed58e60e48a9b))

- **skills**: Add skill management dashboard page
  ([`82d1751`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/82d175107c59b6a24560a3c89329482c96ceab4a))

- **skills**: Add skill revisions, optimistic locking and rollback
  ([`98a7329`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/98a73296b9c59ebbc5f070a8c99dbdd985f0d25a))

- **skills**: Load skills directly from /<skill> slash commands
  ([`ff08f0f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ff08f0fc42a1b70c0591dd20cfcd7defdeaa68d1))

- **skills**: Seed default skills from preset prompts at startup
  ([`f85455f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f85455f664b8a2344712b74695bcd9db9f152cdc))

- **usage**: Record per-call AI usage and estimated cost for each turn (XMGPLAT-11865)
  ([`7ea34f9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7ea34f95e93c751aa9cef38342afcbc5764e5d45))

- **usage**: Show per-purpose usage and context fill in the chat UI
  ([`5852ad3`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5852ad35a402a3c5515cfcbcb119ad884beef469))

- **websocket**: Run replies for different conversations in parallel
  ([`16ca2cb`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/16ca2cb6d2e013eddd063a42789630dcdfba8b4b))

### Refactoring

- **config**: Rename model-vendor "provider" to "model family"
  ([`8e4a1c8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8e4a1c8ea6a386426e4bfdf8f15fb484059ce83c))

- **skills**: Use builtin generics and collections.abc in seeding
  ([`3782580`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/3782580b26c9c214b02ceef62dbcf1c37315c153))

- **usage**: Derive summarization model id from the llm client
  ([`dc9d53d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/dc9d53d5da17daa94ed2e52fa5d3ce14a11761d2))

- **usage**: Type by_purpose keys as the closed set of usage purposes
  ([`6815818`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6815818e49fbf574f973912da48ff28cf0332440))

### Testing

- **providers**: Give the fake TLS server certificates key identifiers
  ([`514e302`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/514e302897ec472e4e5ef2e19595fe405fd8300e))

- **providers**: Provide dummy AWS credentials in model profile tests
  ([`55abf12`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/55abf124fe903c3257afca903f98d9cbb71386a4))

- **websocket**: Let the done-callback run before asserting background tasks are cleared
  ([`072053c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/072053c919f5473b36decc00c006030a2c8ce338))

### Breaking Changes

- **config**: AUTOCHAT_PROVIDERS is removed (use AUTOCHAT_MODEL_FAMILY). The
  token_usage_events.provider column is renamed to model_family on startup, so stop old instances
  before upgrading. The bootstrap config keys available_models[].provider and
  available_model_groups[].provider are now model_family, and the Python helpers listed above are
  renamed.


## v4.3.0 (2026-11-12)

### Bug Fixes

- **chat**: Address review feedback on prompt caching (XMGPLAT-11867)
  ([`29154f6`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/29154f6a793884f81cba032fa1f3d758cfae2253))

- **chat**: Show what the user sent, not the artifact marker, in reloaded history (XMGPLAT-12228)
  ([`e191cf9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e191cf91aa6d53510b84617f2768bd92e8fb86d4))

- **frontend**: Address review feedback on reply notifications (XMGPLAT-12045)
  ([`000a13a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/000a13aefa81f9c86851c76d1c9d8578a071d37a))

- **websocket**: Bind sign-in to the verified credentials and recheck the sender on every delivery
  (XMGPLAT-12228)
  ([`23711f8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/23711f8ac853898c5f4a0888e3cb53274474a6c2))

- **websocket**: Bound every send under a lock, order notices with deletes and keep failed requests
  out of running turns (XMGPLAT-12228)
  ([`5d1a8d5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5d1a8d566d890eac571b74323ed673e8c3b5f561))

- **websocket**: Cut running-turn history by message id and drop stalled follower tabs
  (XMGPLAT-12228)
  ([`c7385e0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c7385e07a257ac33a2a696aed5ea5fa98fd652bc))

- **websocket**: Fan out only for verified senders, send to tabs concurrently and acknowledge under
  the lock (XMGPLAT-12228)
  ([`b162d36`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b162d36337f97ccb0915e276ff91772a5aee9d2c))

- **websocket**: Serialize lazy creation with deletes and sign out tabs whose SSO session ended
  (XMGPLAT-12228)
  ([`1a84694`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1a84694ba0d093fae611789e72c451710c75c5a0))

- **websocket**: Serialize loads with deletes, bound load sends and skip signed-out tabs
  (XMGPLAT-12228)
  ([`f9d7f4b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f9d7f4b36f7fbb20dbddf754621735c07377c065))

### Chores

- **chat**: Add debug prompt-cache summary log (XMGPLAT-11867)
  ([`c57a2a1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c57a2a12f862c4c6f8d9d9d50fc622205b265ad8))

- **deps**: Sync requirements.txt from poetry.lock
  ([`248bf66`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/248bf6649f00124adc2383113fa19b9420fe8ecf))

- **deps**: Sync requirements.txt from poetry.lock
  ([`7f485cf`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7f485cfcec3330b7a61a9a6dd54f2251c2c02809))

- **deps**: Update python-minor-patch
  ([`daaf836`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/daaf8363c2d99ef5e1b011c4917076a06322573e))

- **deps**: Update python-minor-patch
  ([`2b011df`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2b011df312453f74c2476f590ef2b73ca2db06dd))

### Features

- **chat**: Bedrock prompt caching with cache-token accounting (XMGPLAT-11867)
  ([`123c5c2`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/123c5c28934b9a26fecd5856a19c7ebf8efa9d44))

- **frontend**: Notify via OS when the agent finishes replying (XMGPLAT-12045)
  ([`3ffa217`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/3ffa217996296dec2ad8ff5632742a3b5f974fa8))

- **websocket**: Sync running turns and conversation list across tabs
  ([`d9fdd2a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d9fdd2ac88de32d8215f6f34b2cdca0bb923a945))

### Testing

- **websocket**: Fix stalled-follower mock so it hangs instead of raising (XMGPLAT-12228)
  ([`baf98a2`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/baf98a29329451e393b9ded6f772e4a3395bcafb))


## v4.2.0 (2026-10-30)

### Bug Fixes

- Bound text-envelope field names in artifact markers
  ([`838d9e9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/838d9e9c1a3a03b0c89caf8db4ca5a95da78bc23))

- **artifacts**: Keep statistics admin-only and advertise stats security
  ([`10e0eb6`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/10e0eb6955e3a201be41b71370c08f7ce5607428))

- **chat**: Bound artifact reads and preserve retry handles
  ([`324317e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/324317e5841d11d117f9529b4d89846359031cca))

- **conversation**: Never let auto-title overwrite a manual rename
  ([`8b9384c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8b9384cfdb482995ed1781ce5c7ad383499bafcc))

- **logging**: Improve chat and RAG diagnostics while reducing log noise
  ([`959a066`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/959a066c3d6f2b253f1663f655bba6d03c45a8c2))

- **manager**: Emit tool_call_end for both exceptions and cancellations
  ([`8035c0a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8035c0ae9507898b599b993028d365009b12bea5))

- **model-config**: Resolve Default region to configured default_region
  ([`88e706a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/88e706ac65a02d628069f7e9c269b00e554282ad))

- **tools**: Bound decompression output and size artifact quotas for capped responses (PR #207
  review)
  ([`c10f5ff`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c10f5ff6d2121068854e910440ab736fb4717945))

### Chores

- **deps**: Sync requirements.txt from poetry.lock
  ([`6a5194a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6a5194a6b58393d033c0e52bbb2b8ab24cd42b5a))

- **deps**: Sync requirements.txt from poetry.lock
  ([`7ff7202`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7ff720227f4444c70a4dcf4f65bbeb3730ed2264))

- **deps**: Update dependency express to v5.3.0
  ([`67bd54f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/67bd54f9b83590ec3d54b4195db1a9474d171c14))

- **deps**: Update frontend-minor-patch
  ([`1def7dd`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1def7dd00522f1c904d385f2d1fdfcd14d220cb2))

- **deps**: Update python-minor-patch
  ([`429e2a7`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/429e2a74f3183ceb0b3c70748e15fca6df09af90))

- **deps**: Update python-minor-patch
  ([`bfc6f82`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/bfc6f82b15bf46a2d0738189cb150c3413ad4539))

### Code Style

- Sort imports and fix test formatting
  ([`1508d28`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1508d28d640cf895cc6480963bcfd4c70cf123c9))

### Features

- **artifacts**: Expose aggregate session artifact statistics
  ([`7b918e3`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7b918e3fbcbbfb760fed9952bd491ca1f60d3dcc))

- **artifacts**: Replace oversized messages with session markers (XMGPLAT-11846)
  ([`7248ef7`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7248ef7d82bafeb91a44fc38b91d759f2cc44bf7))

- **artifacts**: Use RE2 for regex grep and advertise artifact handles to the model
  ([`94f4499`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/94f449981dc677996bfe6e36b39b769bb0aadb5a))

- **chat**: Archive oversized messages as scoped session artifacts
  ([`af688ed`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/af688eddaab0b21a5cacdab68a0ed3e033126165))

- **tools**: Add internal artifact read and grep tools
  ([`2b036b0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2b036b0d885d9480fc76b7208ad6b01b2986e9be))

- **tools**: Stream and size-cap HTTP tool responses (XMGPLAT-11844)
  ([`a2790b3`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a2790b3e66d10e34df2585d65199f414d94e64e8))

- **tools**: Stream per-tool-call start/end events to the chat UI
  ([`a3c3f73`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a3c3f73ce23c48cd0c045fa9945a3c1120c487bb))

### Refactoring

- **artifacts**: Simplify marker and debug logging constants
  ([`f5d1f85`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f5d1f85b8337752e23452231c083f1cd2cdd1766))

- **plugin**: Extract tool setup into _init_tools and harden tests
  ([`5c793b9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5c793b9cb8f35c7986072b96ca25e70b6601a800))

### Testing

- **artifacts**: Patch health route names without a dotted module path
  ([`2789347`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2789347735bf4a6bf5f9bcfad30b09ac03b352a6))


## v4.1.0 (2026-10-16)

### Bug Fixes

- **chat**: Restore transcript on reconnect and scope turn frames
  ([`7eca46b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7eca46b8bc6aff836b9eb3f6c0c9068cc0f37b93))

- **context-budget**: Classify numeric JSON arrays and dedupe mirrored tool_use blocks
  ([`aaacf9a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/aaacf9a52dbe4b13bfbd318a81940a030c40c1b7))

- **session**: Close takeover auth bypass and capacity-ordering race (Copilot review)
  ([`3399390`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/3399390b17c5a1f3d480ce3a37758799d3a817bf))

- **session**: Reject or evict colliding reconnect sessions by user identity
  ([`729bed0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/729bed0f2f8ce4a591f181fc7400a1e6594a8e7f))

- **websocket**: Keep socket responsive and transcript intact during long turns
  ([`6edbae4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6edbae4e1d8b8c2b9c3e4792e8968dee0adc1900))

### Chores

- **deps**: Sync requirements.txt from poetry.lock
  ([`edb07a7`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/edb07a746e726056c53889dbb31e193a66888ef7))

- **deps**: Update python-minor-patch
  ([`e1db4f5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e1db4f5ec85af37be3daaa86e400571dc524d171))

### Features

- **context-budget**: Add model-aware input token estimator
  ([`d2225f9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d2225f976fd307ed1a840e7c90574be9f928b2cd))


## v4.0.0 (2026-10-13)

### Bug Fixes

- Address PR review mount and E2E asset issues
  ([`ec2fb61`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ec2fb61d156348aebf4abdc6f973a6c650a1323c))

- Correct SSO callback origin and Vite's default dev port
  ([`c860a80`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c860a8099e755e6aa5f7a93c017ec6a3dc933286))

- Reject unicode-whitespace source names, scope chunk counts to page, preserve UTC offset
  ([`21964d1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/21964d1f6717824866f6494863265d7f6b860679))

- Serialize KB source deletion with ingestion and safely encode names
  ([`f6ee133`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f6ee1333b053e3c3c670db5284dd1f30392433e0))

- **conversation**: Accept null title in conversation_list frames
  ([`fb3a0a5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/fb3a0a584b8831f2efa0c7f4d66a17129220923d))

- **conversation**: Avoid closing tool loops running on other workers
  ([`cee9b30`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/cee9b3096c783deaf72305b39b01a66210057e55))

- **conversation**: Fix title slide distance and add end-of-scroll pause
  ([`9f4de71`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9f4de71bff046660431b5a5a100de9e9965c9f5b))

- **conversation**: Keep chat state in sync across thread changes
  ([`d895e60`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d895e6084785b9cb260323a6edb81675dd5fd95e))

- **conversation**: Keep list loading when a conversation has no title
  ([`4cda18b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4cda18b67e927021070ffc15221c9ab5d2c58905))

- **conversation**: Keep sidebar title scroll speed constant
  ([`ba001b5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ba001b5836ccee5b6d64dc08561d51976abba73c))

- **conversation**: Report in-flight turns and close interrupted ones
  ([`5fc44c3`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5fc44c3f8d41f1e2abdaacbce2ef826284ee4003))

- **frontend**: Improve loading and control layouts
  ([`7a96307`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7a9630709d84ef16e42c53c91926e00b5c9ef268))

- **frontend**: Normalize unknown error in CatchBoundary onCatch handlers
  ([`8bb1cd8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8bb1cd8d7e019ce1086c043dd2165fa3ef1f55b3))

- **frontend**: Proxy chat websocket upgrades in vite dev server
  ([`465608d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/465608d16b5089edf49ba6752d91144131659c90))

- **frontend**: Raise --destructive contrast on dark surfaces
  ([`aab5f46`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/aab5f46379beef623a79bc9c61388df4329eaf43))

- **frontend**: Serve the bare spa base path in development
  ([`99a732c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/99a732c2d8bd861dbe9fb49077bd3c69b43b9362))

- **frontend**: Show progress while loading split routes
  ([`dc79d48`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/dc79d480d77108ca7e546d9db3930ebddf8d0c07))

- **messaging**: Follow transcript growth at a steady scroll position
  ([`538426d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/538426dab5a19b24a9731bb71e8c6f7ecf01cb78))

- **model-picker**: Stop submenu jumping on open
  ([`f1b4bce`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f1b4bce20acb8d507222ec5a00741a9debce26fe))

- **renovate**: Scope npm rules to frontend/ only
  ([`d592be8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d592be8d8f756e21fedf6980dd2212763ef21569))

- **telemetry**: Show model display names in usage chart and table
  ([`2a3b354`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2a3b354b1351cb46112b31fc50e3ba7dcc94a195))

### Chores

- Remove duplicated screenshots used for debugging
  ([`0615a52`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0615a527d9ab67b4c424cb106d9f81e4a0436d39))

- **deps**: Sync requirements.txt from poetry.lock
  ([`eb1ad9d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/eb1ad9db128219302825716bda6d3ac0a49a48ef))

- **deps**: Sync requirements.txt from poetry.lock
  ([`1410271`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1410271d19894bfb1d7ee18877f1bc6037aa89e3))

- **deps**: Update dependency pypdf to v6.19.0
  ([`13a654d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/13a654d4ca6ad831c7f820959222542c133343a5))

- **deps**: Update frontend-minor-patch
  ([`9963dcd`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9963dcd91154e0a8120d720f5a4f73ab2b7c3f14))

- **deps**: Update python-minor-patch
  ([`8313079`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8313079de2ea7a9ba37a99460ae5f35de2068c09))

### Code Style

- Apply black/isort formatting after main merge
  ([`b0b06ce`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b0b06cea871ab5761f36f53bd3958339821d8d8c))

### Continuous Integration

- **renovate**: Track frontend npm dependencies
  ([`40f4839`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/40f48394984518381866917892f7b0c52ab9b77c))

### Documentation

- Fix root README quickstart and flag stale archived auth docs
  ([`c06a6c9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c06a6c9338e113b7b0b611d68c766930a01222b1))

- **examples**: Document the separate frontend dev server requirement
  ([`faa3095`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/faa3095341e94f1c2ada3861a609c0c378dd3f5c))

- **frontend**: Reconcile dev server default port to 3000
  ([`c8734a5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c8734a57bbd15e13b5d0ef7c5aaea4d5c0f4857e))

### Features

- **admin**: Restyle dashboard with blue theme and nav icons
  ([`c9ddf05`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c9ddf050e85cb43602145d2967274e6290e4525f))

- **admin-kb**: Migrate source deletion to path-based endpoint
  ([`af9a262`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/af9a2621011c4ac82f1dfa12c207f33bcfae4bf5))

- **chat**: Publish ssoLogoutUrl in the bootstrap payload
  ([`b0528c4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b0528c4f0b6ff477bc332d1b5c92ce82d2238e92))

- **chat**: Support configurable UI paths and stabilize WebSocket chat
  ([`d9ebccb`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d9ebccbb4a14e6e91547b589e44f4e796206d71c))

- **chat-ui**: Add collapsible sidebar rail and date-grouped roster
  ([`2a516fb`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2a516fb781e0d8218b86307d4818016de2587ea8))

- **chat-ui**: Animated jump-to-latest button that clears the composer
  ([`f396bac`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f396bacc7f995f6afb3a38bd7c3cc23c57181d32))

- **chat-ui**: Move model picker into the composer and settings into a dialog
  ([`aad418f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/aad418f84013fca21758af813dc51e591f60c58f))

- **chat-ui**: Move the user menu to a header avatar and polish copy
  ([`62abf23`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/62abf23ab48369e83b3500aed9c7dca92220d9c0))

- **chat-ui**: Widen layout and restyle preset bar and welcome state
  ([`ce90c8e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ce90c8e4dc8adfb9cb4e89765d803f1dd90cb1dd))

- **frontend**: Add account theme options and constrain model menu
  ([`0061ab2`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0061ab2ce950f3d47fefa6472ce5f7b66f3716af))

- **frontend**: Port KB Sources admin view with override and linked-PDF support
  ([`7b0ae98`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7b0ae98107b0b7a5c521f5204b1121f02289e2e0))

- **history**: Stamp user messages and share history formatting
  ([`91de55b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/91de55ba960ce4bf586a05aa2e9c80d3538e081f))

- **kb**: Add paginated source summaries and dashboard filtering
  ([`c06a410`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c06a410a8b26d023286da899da10b2c62b04987e))

- **kb search params**: Search params for kb sources
  ([`a691a3a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a691a3a387100fc0f5005ea6d69f3816c6e7ab3a))

- **knowledge**: Add AI synthesis opt-in to web crawl and file ingest
  ([`be533ee`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/be533ee925a51d16f8d21fd4ce16a0de828aed57))

- **messaging**: Show thinking state while awaiting assistant output
  ([`8f81c45`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8f81c45b46a89cebbe14f09889acc1b8b3d22d47))

- **release**: Bundle the built SPA into the autolangchat wheel
  ([`4540e51`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4540e51cabcdd6114530c69d920ac3e9e281feea))

- **review**: Prioritize decisions in the feedback drawer
  ([`5c4d8bb`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5c4d8bba90b25646f60d789196f2ad3b0d5f7175))

- **sso**: Renew sso session periodically and notify on expiry
  ([`76fb77a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/76fb77a0281dbfb1ee2c34654a260b6e191a10ad))

- **ui**: Replace Jinja chat UI with React SPA frontend
  ([`3052bfd`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/3052bfd89efabc3d9cbabb72218579607d7f00a8))

### Testing

- Isolate example plugin import from AWS initialization
  ([`d0b43d0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d0b43d086e0647e0e890398076878001594fab08))

- **chat-ui**: Use /chat mount path in header and usage route tests
  ([`b2085b0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b2085b0ad31233d405b2a1285c5e6ec5760c04cd))

- **config**: Update gpt-oss-120b max_output_tokens expectation
  ([`60d8ae4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/60d8ae4564e32edc6e9de5959bcc6a9e13cec23d))

- **frontend**: Add opt-in live e2e smoke against a running backend
  ([`5083e3c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5083e3c713ffeb9baf22f15c4c714e5f9218e046))

- **frontend**: Apply test-audit DROP and MERGE proposals
  ([`550ebad`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/550ebad70c6f92e411516b3870f261454e2a38e7))

- **frontend**: Apply test-audit-2 DROP/MERGE proposals
  ([`48df305`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/48df305676141bfdda4d77b14fd0fe51e06d47a0))

- **frontend**: Close test-audit-2 review items and add e2e watch mode
  ([`aab5f46`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/aab5f46379beef623a79bc9c61388df4329eaf43))

- **frontend**: Migrate test suite from vitest to jest
  ([`e5ad318`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e5ad3182b65006955b4d09b9ec341e1a6971104f))

- **frontend**: Prune redundant unit and component cases
  ([`c61a053`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c61a053858145d71c0a05475548cfdeb26f3c7a3))


## v3.2.0 (2026-09-28)

### Bug Fixes

- Address Copilot PR review comments on PATCH source override (slash-safe path param, partial-delete
  audit counts)
  ([`8790d70`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8790d701d4d7025dce732465bdaa4713e02d3f1d))

- Address Copilot PR review comments on token expiration handling (PR #150 review)
  ([`8cc6781`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8cc6781673781836c98b9d75c45107d7f4a6a8b4))

- Address PR review comments on linked-PDF crawling
  ([`391508a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/391508a56794780729200c032d65debb03b37a1e))

- Close XSS token-leak and false-positive tool-error classification (PR #150 round 2 review)
  ([`adcf8b3`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/adcf8b30491825875826f73dfd3a0ccb30a57471))

- Correct token/char units mismatch, delimit untrusted synthesis content, add PUT override
  synthesize tests (PR 160 round 2 review)
  ([`9c57ea7`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9c57ea79f33452a432fd0aaa570af11f5fc7f3e4))

- Drop status_code from nested legacy tool-error dict, guard non-numeric exp claim (PR 150 round 6
  review)
  ([`0c6af30`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0c6af303f04c48a785c0abc771bb99705b26c0fa))

- Enforce auth_expiration_behaviour server-side for refresh_session_token message (PR 150 round 9
  review)
  ([`e11ce0d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e11ce0d42f3544bd27aab583a4381b176d15c3fa))

- Normalize content_type when detecting PDF uploads, add real-pypdf test coverage (PR 155 review)
  ([`f9f62e0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f9f62e02e58e965217d9f949acf001395721d409))

- Raise RAW_CONTENT_SYNTHESIS_INPUT_FRACTION to 0.65
  ([`a620f92`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a620f924452c5f67bb3a63c6103aa7b8aa966f0d))

- Raise RAW_CONTENT_SYNTHESIS_INPUT_FRACTION to 0.85
  ([`19931b9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/19931b913d8cd8eb90af0d14e38d6af066c82f40))

- Reissue sso_session_token cookie on refresh so long-lived tabs survive reconnects (PR #150 review)
  ([`5ab6c11`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5ab6c11807e7f185674f36dd797ff8790d191e39))

- Renew SSO cookie immediately on load, fix malformed markdown in sso.md (PR #150 round 3 review)
  ([`c9b0127`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c9b012790efecc9fa10b2cb45a5d2a2b6242d2c8))

- Replace fragile tool-error shape sniffing with ToolHTTPError, stop leaked SSO renewal timer (PR
  #150 round 4 review)
  ([`0bffcf5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0bffcf5d4b477e0d7d0e90bb38619f78751a3916))

- Restore backward-compatible tool-error shape, populate silent-cookie token expiry, destroy renewal
  timer on auth_expired (PR 150 round 5 review)
  ([`77eacd4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/77eacd495dcd340c8b7fd27b7d53b12a0fc1451b))

- Treat empty synthesis response as failure, document PDF upload support (PR 160 review)
  ([`19339b6`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/19339b6fac3e2b462c08a8e90ba3bb98b16eeccb))

- Use activity-neutral session lookup for refresh_session_token message (PR 150 round 8 review)
  ([`d4f6626`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d4f6626d8c9c631cdac14f3d0757a95e13afd352))

- Use refresh-generation counter instead of access_token equality for refresh dedup (PR 150 round 7
  review)
  ([`60b7f93`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/60b7f93a0d14f823bc2da9907b666634fd0b044d))

### Chores

- **deps**: Sync requirements.txt from poetry.lock
  ([`0e2cb19`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0e2cb1904ca13cf218346b3bb48c8a28f63b8ec2))

- **deps**: Sync requirements.txt from poetry.lock
  ([`47fdecb`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/47fdecb82e99f8c5a71e8a5707f1e8dea642dd87))

- **deps**: Update dependency poetry to v1.8.5
  ([`5f8a5a5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5f8a5a55dd2bf367253f30e2043d550ff93122f1))

- **deps**: Update python-minor-patch
  ([`8549a96`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8549a9639c2276bf4a6719b468a33c4b5427bfad))

### Features

- Pre-flight input-size check before synthesis LLM calls
  ([`d9721aa`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d9721aa7dbc4da06f6b5a1efbd434a5525456ac4))

- **auth**: Add configurable SSO token expiration handling (XMGPLAT-11046)
  ([`ac064cb`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ac064cb713393ec7bcaa8e8cca02ba457ba5e40d))

- **kb**: Add PATCH /admin/kb/sources/{name} to override existing KB sources
  ([`0baf2e7`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0baf2e7ef5f6840e6c0985909a97ad3d4f72c7ab))

- **kb**: Opt-in AI-synthesized documents for KB source ingestion
  ([`41c54c7`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/41c54c78a66fa94063aa4e6054c8bbbf9cb7bc40))

- **kb**: Optional ingestion of linked PDF files during web crawl
  ([`2cd7aba`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2cd7aba6ec50e48d2c229e4da5ba4f6e675ad3b0))

- **kb**: Support PDF file extraction in POST /admin/kb/sources/file
  ([`411b7b8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/411b7b8fbe9bfd5b6cd95c34c88b2a040cfcd4aa))

### Refactoring

- Rename KB source override endpoints from PATCH to PUT
  ([`9cb7c01`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9cb7c0188659ddd73fade963e2ed677eb9cce5a8))

### Testing

- Decouple model-profile assertions from live langchain-aws catalog values
  ([`c93a517`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c93a517b1392b9ba33fe693929101819cf83ccad))


## v3.1.0 (2026-09-07)

### Bug Fixes

- Avoid chunk-count join in bulk source delete, associate KB Sources form labels with inputs (PR
  #147 review)
  ([`e1c7c86`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e1c7c8684dcb22dcf36dbf27a0e9a6a483eca11e))

- Bound token_usage_store.record_turn() with a timeout
  ([`6794fd4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6794fd44a23f0bec0ec42f721cef4cbb5b650acd))

- Correct allowed_domains [] semantics, case-insensitive Content-Type, fast-path 409, embedding
  count validation
  ([`7d19a01`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7d19a018844eeb9b79ebb3df8a72e0bc27c4ed01))

- Enforce max_pages on fetch attempts, make file upload optional for custom 422, fix stale docstring
  ([`0d3b491`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0d3b4916c98fc850b03de2b4803c1fa83f51f92b))

- Exclude blank/whitespace source names from GET /admin/kb/sources, assert re-embed via store
  side-effect not chunk_count (PR #147 review)
  ([`6e77fe2`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6e77fe2f66790aebe73acfac68e356fa740cdb90))

- Guard against reverse conversation orphans, skip sweep on degraded store, fix flaky CI import
  ([`b426d9f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b426d9f4abec503fb50e4a13215b37f5af81dd40))

- Handle 204 in apiPostForm, batch delete_kb_source to avoid full id list (PR #147 review)
  ([`4c79fb0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4c79fb055927b7627bd3ff14b9edb9fffd65a15c))

- Parameterize TTL sweep query, schedule sweep after conversation store opens
  ([`6d558ed`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6d558edf25c3947a8d75b9c24898e40c82ab0a28))

- Re-check document source under lock before bulk-deleting by source name (PR #147 review)
  ([`d5b789f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d5b789fc2a0b5f5a6c22964dac0dc404ab583fc6))

- Recognize any callable lacking record_turn as a token_usage_store provider
  ([`c1e76b4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c1e76b40c315df77b12a5061507c632fac4b4cd6))

- Recognize functools.partial as a token_usage_store provider callable
  ([`8d6bc19`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8d6bc19acb02f6f8798e7e72dfa79e9f0928c243))

- Resolve token_usage_store overrides and await async providers
  ([`98fe84b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/98fe84b2ceb16ff139b1e82bc3444a752eb64980))

- Skip token_usage_store resolution when disabled; widen provider type
  ([`7f2dcd1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7f2dcd1882f02184c5a8b3ae7e633156466eb605))

- Split cleanup exception handling, fix root cause of flaky 3.10 CI failure
  ([`d0f18f5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d0f18f55e72286112c16535a041c774df01872c2))

- Swallow token_usage_store provider errors; resolve once per turn
  ([`2904d64`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2904d6482e8240d1a76c7292a8b1d14ad14189be))

- Write back generated message_id into graph state for correlation
  ([`2b0ea22`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2b0ea225401097eb363f41dca4dc705de9103da5))

- **conversations**: Delete orphaned conversation rows on checkpoint TTL sweep (XMGPLAT-11388)
  ([`1837b83`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1837b839a7f938dbe8228c19b440787929de99ca))

- **kb**: Add lightweight phase accessor, close uploads, short-circuit exhausted upload cap
  (XMGPLAT-11220)
  ([`93d1f9a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/93d1f9a1b763ae89d53e91cd95cc04ccf6487113))

- **kb**: Apply SSRF protections to sitemap fetching (XMGPLAT-11220)
  ([`163bacb`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/163bacbb31028e256f246f850c1849e36a028de7))

- **kb**: Batch per-chunk thread writes, fix redirect-aware error/progress reporting (XMGPLAT-11220)
  ([`13908c9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/13908c9cc4417d2e9d5c7f6f3e28ed144005d2e7))

- **kb**: Harden source ingestion against SSRF, unbounded uploads, stale chunks (XMGPLAT-11220)
  ([`bc99f06`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/bc99f067b7d2d084fb8141076f64a20c4925c2c7))

- **kb**: Use post-redirect URL for indexed docs, document upload_too_large, fix flaky CI import
  (XMGPLAT-11220)
  ([`8a0f06e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8a0f06e0b17c2e33836646ce75c0918f67e34d0c))

- **python310**: Explicit subpackage attribute binding in __init__.py
  ([`6190a11`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6190a11bd237e1bb58a9c30684d455f12d41feac))

- **tests**: Guard against stale stub module causing intermittent CI failure (XMGPLAT-11220)
  ([`b6a0fa7`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b6a0fa7521c33cc2d53b932d5023fb8e914c5be5))

- **tests**: Stop several ad-hoc autolangchat stub loaders from leaking sys.modules entries
  ([`f037033`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f037033a405495cc1a5861bfbee2c1b5ebfc72ad))

- **token-usage**: No-op without a session/thread id; keep token_usage_store live at runtime
  ([`7d23b6e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7d23b6e1caec6e1cbf0ecc8631ea27887583a478))

### Chores

- **deps**: Sync requirements.txt from poetry.lock
  ([`5f52fc2`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5f52fc2fe19e36afed04871683c4f592e04168d1))

- **deps**: Update dependency highlight.js to v11.12.0
  ([`abfcc5b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/abfcc5b0e2f9ecf4ed7255f8a44d438af886c11b))

- **deps**: Update python-minor-patch
  ([`9827db0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9827db0b9d29575ac3e6c2169f06dbecf8c38ea7))

### Code Style

- Fix black/isort formatting in __init__.py's python3.10 fix
  ([`ebad939`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ebad939a1d3b0864f8a732f91bbe776b282d7da7))

### Features

- **conversations**: Add bulk delete for selected conversations
  ([`e1c517f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e1c517f556e88844b76f35eb322333c8e25ed821))

- **kb**: Add dashboard UI to populate and manage KB sources at runtime (XMGPLAT-11221)
  ([`2acc65e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2acc65ed1411088ed0b4838f404e9e29384eed08))

- **kb**: Populate KB via web crawl or file upload at runtime (XMGPLAT-11220)
  ([`05ed49f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/05ed49f5647e8f346f757d07ead4366de6254dbf))

- **token-usage**: Record token usage inside the LangGraph graph for all chat_graph callers
  ([`62d9dc5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/62d9dc57e9485ae14118bc90af7abe79a701a3d7))


## v3.0.0 (2026-08-10)

### Bug Fixes

- Address Copilot PR review comments (pending-poll counter reset, next-param path traversal,
  silent-auth access_token requirement, doc URL)
  ([`488fea8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/488fea89f8efd7cac46df061259c797593cb3c73))

- Address Copilot PR review comments (retruncation flag timing, log PII leak, doc table header)
  ([`2f6a44c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2f6a44c3ced7de02947fa066ace870344dd401e8))

- Address Copilot PR review comments (string concat, docstring, docs fallback wording)
  ([`e760907`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e7609070d35ebce204e5a56396b6f07d6a4a1e98))

- Decode percent-encoded dot-segments in _safe_return_to before normalizing
  ([`45f862b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/45f862bebfa949947c272b234dc7c880e6559139))

- Move stop_reason out of token-totals table, correct type to string (Copilot PR review)
  ([`090aaa4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/090aaa4fd8a7395de1242dcbe37a9056ce965204))

- Scale truncation thresholds to model context window, remove static config (XMGPLAT-11175)
  ([`831b1a8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/831b1a8e295d03ad641a5a3c1aba99bc2e90f333))

- **chat**: Address PR review on user settings persistence
  ([`e9d5a13`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e9d5a13e71e59480c5125cb6f35f528d27032dab))

- **chat**: Repair bad main merge and refresh the lock file
  ([`65b018b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/65b018bf71f21f52ef8192d59fb141473f240e16))

- **chat**: Surface Bedrock stopReason in graph and websocket metadata (XMGPLAT-11208)
  ([`218d1bc`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/218d1bc3233e8650f40befb09cb4766ef48b4ef8))

- **mcp**: Enforce require_tool_auth on tools/call, fix stale docs
  ([`5049658`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5049658e1764442e791ceeefb10aa83663997781))

### Chores

- **deps**: Force mcp version <2.0.0
  ([`d75bc18`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d75bc188a8297d5d51041c217b9c4582ef381fb3))

- **deps**: Sync requirements.txt from poetry.lock
  ([`4ec2a83`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4ec2a839fe80808718710d7f669812f7ccb62768))

- **deps**: Update python-minor-patch
  ([`85338c3`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/85338c31ce8f1d7b4a8e381faa2362dd4636f6b3))

### Documentation

- Fix MD049 emphasis-style lint errors in configuration wiki
  ([`9836f52`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/9836f52cbf62bcb12849cf8c3959cefca9ca297a))

### Features

- **chat**: Persist per-user settings and add per-model Bedrock handling
  ([`54d4410`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/54d4410053009d1692cf1644013d0c98da1b83e7))

- **mcp**: Add MCP server support
  ([`a436399`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a4363990f7c54bb484309afd13e440a4ae9bc4c9))

- **sso**: Auto-authenticate from deep-link query string and shared IdP cookies
  ([`af17594`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/af17594f2ab0ba2120e7b033b0762ff1e268b44e))

- **summarization**: Support separate model/params for AI summarizer
  ([`45a7c47`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/45a7c47e008dd4409ff6e69716100cd14607227c))


## v2.1.0 (2026-07-20)

### Bug Fixes

- Align conversation-persistence fallback gate, config bound, and docs
  ([`8241ad3`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8241ad344536287e8fb5b495cc745ccca9f99c11))

- Cap max_tokens overrides against the effective model's max_output_tokens
  ([`06c2026`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/06c20260fbd9397e4b5cefbc5588b5eedb212367))

- Degrade gracefully when conversation creation fails mid-turn
  ([`d3a72f5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d3a72f5278de30cdd38753f91cbbfe6dd266890b))

- Enforce dynamic-overrides gate on merge, fail fast on missing model profiles
  ([`cbed668`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/cbed6684b919f5ce900c79f30734abe9cc12a92c))

- Harden background tasks, cap conversation_list limit, fix history-unavailable for zero-message
  conversations
  ([`8817141`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8817141ec0d56124aa0f875303c9b4a858b822e5))

- Make conversation sidebar items keyboard-accessible
  ([`4c2ed61`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4c2ed617207bb272ff68175d74dc6c4892f314cd))

- Project conversation_list items to the documented minimal WebSocket shape
  ([`545c20c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/545c20cba0972974499dd63d91f386c53012d2e2))

- Reject malformed config_overrides/override_mode instead of raising
  ([`a0f636a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a0f636ad20c3ff5d8bc558c671ffb5768a6feaaa))

- Update default model comment to Claude Sonnet 5 in .env.example
  ([`788b92b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/788b92bc198a04954f2891dd549dd86b3633af88))

### Chores

- Delete unnecessary comment
  ([`8c6753b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8c6753b0199708824962a4bf103f16498ef526e9))

- Upgrade llm model to Claude Sonnet 5
  ([`2f70582`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2f705824dc3bd6e3f2ea0c79dcc6639ac5d8a539))

- **deps**: Sync requirements.txt from poetry.lock
  ([`ad8f260`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ad8f26004c91afa7d4c32564c73a0311b4a663cc))

- **deps**: Sync requirements.txt from poetry.lock
  ([`8c5ba9e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8c5ba9e7bdb9d4bb4a1cc10364035d242df455ad))

- **deps**: Update actions/setup-python action to v7
  ([`8b8ae4c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8b8ae4c760ceb0cdbeb7bb473fba85a2ae5462e8))

- **deps**: Update python-minor-patch
  ([`dc9f679`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/dc9f679fd92988f4837b4eaba164993032b081ba))

- **deps**: Update python-minor-patch
  ([`e972a11`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e972a11d1210661d62232af47c77146f5c186bff))

### Code Style

- **test_openapi_tool_generation**: Black linter corrections
  ([`83d00b9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/83d00b90cfb937bf84b9a92036a89ad7f7468942))

### Documentation

- **config**: Finish rollout of claude-sonnet-5 default model id
  ([`1216fdc`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1216fdc947d21d1371200167bf053fefdc3b3402))

### Features

- **conversations**: Add per-user persisted conversations (XMGPLAT-10380)
  ([`df772a8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/df772a81a6e83df23615efee8cd4a930b41244c9))

- **overrides**: Add dynamic parameter overrides with settings sidebar (XMGPLAT-9697)
  ([`1c2b720`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1c2b7209b39d57183d76cb3356e16b1d9baf1b48))

### Performance Improvements

- **tools**: Execute tool calls concurrently via asyncio.gather
  ([`8a0a2b5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8a0a2b5db396a7d139dfdf45239cb3a007472ba0))


## v2.0.0 (2026-07-10)

### Bug Fixes

- Add deterministic tie-break to aggregate_by_user; fix fake day bucketing
  ([`50067ed`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/50067edbe6c2e5bc64a1e789ec184a2b53b0383c))

- Add empty-string defaults to skipped-stub; warn when max_tool_calls is None
  ([`6ad4eca`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6ad4eca081482e179581290ee3704081d2bb52a4))

- Align list_by_user defaults, fake-cursor sort order, and test env drift
  ([`83a98b1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/83a98b125280be00587f95453553bf99c548f70e))

- Avoid duplicated 'Error: Error:' prefix; add missing capability test
  ([`0eae018`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0eae01840bd7c7d831de117497fbab1d1ead77c9))

- Clear stale By Day results on invalid range; fix inverted By User pagination text
  ([`7d352b0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7d352b051e64f9e0d77927796136655e7dee6ce7))

- Correct env var name in token_usage sqlite fallback warning
  ([`125913b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/125913b2e65d84571225054d4dcc9bd5d8b31627))

- Correct misleading UTC-normalization claim in aggregate_by_day comments
  ([`012cd9c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/012cd9c951727fa5493b9599cb157530057eecc2))

- Correct stale gen_random_uuid() reference in SQLite schema comment
  ([`c134a8b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c134a8bf33abc70a91221d7e2f882b82c84cf20e))

- Guard empty ID in skipped stubs; remove noisy None warning from validate_config
  ([`bab0b95`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/bab0b95c306cffd15caff5c680b4e44cc1c62216))

- Normalize by-day start/end to UTC before comparing
  ([`fbae8a1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/fbae8a101925a58fe5df0573bd9daae3d6b21925))

- Record actual model used (not configured default) in token_usage
  ([`912708b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/912708b6b3a10424ae8c525ef725dcec32d0ca3c))

- Reset applied state on By Day server rejection and By User ID clear
  ([`b4a05d7`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b4a05d77b7aa9f07a32d3e9ed011550d17762a6b))

- Skip phantom stub when skipped tool call has no ID
  ([`d480fb6`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d480fb6ebe3d5d152178c43417cebd75b81c3490))

- Stub errors for capped tool calls; default max_tool_calls to unlimited
  ([`a01e244`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a01e244f79eba25a372a20d8d8c6ac502a98b952))

- Sync By Day/By User inputs to applied state on nav-switch reload
  ([`2229339`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2229339c1e16da299783ecc0020bc53375cbe85e))

- Use local `limit` var and clearer wording in skipped-tool-call error
  ([`42d71b1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/42d71b15be3c8cf6f2c3c06c705eccd424fdbd90))

- Use TEXT primary key for token_usage.id in Postgres schema
  ([`2b47c7c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2b47c7c51cf5bfe8ed7898d8124e441ba7761e66))

### Build System

- **docker**: Install openssl legacy provider in runtime image
  ([`2e0370b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2e0370b6cbe2af9d15d5018b891840e05bb07ab6))

### Chores

- **deps**: Sync requirements.txt from poetry.lock
  ([`1ea3182`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1ea3182eccb86dce3c384838c2bd9b618068d741))

- **deps**: Update dependency python to 3.14
  ([`2a7b888`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2a7b888fb9e8e88b1fca8d8351872760ff02e6ee))

- **deps**: Update python-minor-patch
  ([`3f4612c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/3f4612cac7d07a22b2a26a1a2b536ab8bf49dcb5))

### Continuous Integration

- **release**: Change triggers for semantic release to stable branch instead of main
  ([`4abb760`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4abb760f5ccb7c5e7c0169627d1e8f82a85226a8))

### Documentation

- Add missing blank line before list in README (fixes MD032)
  ([`1c78e0b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1c78e0b59c202fa3d3a5680bac1bad2ff80cd7c7))

### Features

- **admin-api**: Add token usage analytics admin routes
  ([`83f16b0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/83f16b0dbcebc8e8af5b04323167a738aded31e4))

- **dashboard**: Add Token Usage view to Admin Dashboard
  ([`f1ec350`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f1ec3501b299c846e647dcfdd661d8a02212a203))

- **token-usage**: Persist per-turn input/output token counts
  ([`2ef1c9f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2ef1c9f96079940b744e945ccf5effc2a20a91f1))

### Testing

- Add execute_tool_calls cap/skip/stub coverage
  ([`8b1d97f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8b1d97f806a731e81170ff17d44940b85f6c661a))

- Add Postgres coverage parity for list_by_user/aggregate_by_day/user
  ([`db8e186`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/db8e1864362d2f45c87053192c8eb012a11fbd06))


## v1.1.0 (2026-07-03)

### Bug Fixes

- Add continue-on-error to codecov step to prevent job failure on upload issues
  ([`a5c6be4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a5c6be4e5d5426d1895d0db3870c08e0b37a7fcd))

- Add percent-encoding note for URL-shaped IDs on reset-credibility endpoint
  ([`c9abbc3`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c9abbc38388b4f5118537fa8723eb3900f79a014))

- Address Copilot PR review comments (role guard, list content_len, stale comment)
  ([`6b36daf`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6b36daf077d3d0bb1dfbfc42ee47056b85c4bd24))

- COALESCE credibility_score in Postgres adjust_credibility; fix document_id type in description
  ([`aeceb0d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/aeceb0dc969c85812e437060c722e9321a42eb08))

- Correct reset-credibility route paths and doc errors in wiki
  ([`6d29ac5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6d29ac5a0be273f435997c205f68d3631d4ccde8))

- Gate rated-feedback credibility signal to APPROVED-only (reject Copilot review)
  ([`7ffb1d2`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7ffb1d2362f7d6b8900b9c55badbd15f08ac0fd6))

- Guard cited-doc override to source='feedback'; clarify citation_boost docstring
  ([`e7e3511`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e7e3511db285b570d4fddd21822992217021b452))

- Guard non-dict tool_results entries in content mirror regen and debug logging
  ([`87c020c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/87c020c957c40ae424b1f5061fdd821704381f66))

- Update test_metadata_kb_path to expect document_id key in kb_sources
  ([`c87b097`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c87b09786f513d13db92f95e4137442cf71bd2bd))

- Use 'files' instead of 'file' for codecov-action@v7
  ([`b2a8584`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b2a8584619c54c6c47aacd1f5e141581021292bc))

- Use _get_tool_result_payload in content mirror regen; fix stale comment in preprocess.py
  ([`8ad3a15`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8ad3a15b91e173a961dc13617c255b4a756f7d75))

- Wrap adjust_credibility in asyncio.to_thread; deduplicate doc_ids in feedback signal
  ([`362b5e1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/362b5e1ef631829927bf574b670aa7d75101d739))

- **admin-panel**: Make tag filters case-insensitive and auto-apply
  ([`e6d2a97`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e6d2a97c34847419f7d90380fdd1d579fe8473d9))

- **chat-ui**: Restore textarea focus after response unlock
  ([`56f2463`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/56f24636d6a454506b835f0b8477170ff789b793))

- **deps**: Regenerate poetry.lock to match pyproject.toml
  ([`006ad3f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/006ad3fbce53bb80981d338188038d9e7960182e))

- **feedback**: Atomic conditional delete to close TOCTOU gap
  ([`8c4acae`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8c4acae0f0757dcdf60be499e322544623d604cb))

- **feedback**: Restore null guard in enrichment url validator
  ([`c2e92bf`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c2e92bfedab13cf735d1088906f26b9ef7311de1))

### Chores

- Changed default behaviour of the feedback metadata, hidden by default
  ([`387db96`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/387db9656792b1d9f3d8c21072ad6c0274e2cfea))

- Move python-semantic-release to dev dependency group
  ([`82fb9e0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/82fb9e0d1ce7c3a5f7b2eb14319d26bab2b3baa0))

- Remove autochat_feedback_metadata_enrichment_max_bytes var and logic
  ([`567b457`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/567b4575b0d2b8dc00ef51d25d639469e836605e))

- Remove dead code, deployment.py
  ([`b0a0f1a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b0a0f1a7fea96138f8879265a24a1e72ea929f6b))

- **deps**: Sync requirements.txt from poetry.lock
  ([`d59c67e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d59c67e142c7ccd1fec10e2bd105f34945275fe5))

- **deps**: Sync requirements.txt from poetry.lock
  ([`6571864`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6571864d7f721b5392d8e09133416f419346b914))

- **deps**: Sync requirements.txt from poetry.lock
  ([`a55e5f6`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a55e5f6a76b9505a7b4715e78a96d941e49857ae))

- **deps**: Update github-actions-updates
  ([`0f7cf79`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/0f7cf7920706d13e03f632d2704debaf94cc7147))

- **docs/tests**: Added websocket client documentation and unit test
  ([`b72b142`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b72b14290a2801d65215f9649f49b1fcc5bb8de3))

### Code Style

- Apply pre-commit autofixes (flake8 noqa, prettier)
  ([`88210be`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/88210be6ad1fcb6ce1089b8ebf7e62606387a0cd))

- Fix black lint issues.
  ([`2974c1b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2974c1be95fdc749d653fd8e84c87429b003d62d))

- **feedback**: Apply black formatting
  ([`6fc3bb0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6fc3bb02a679d7df777eaac88effd443576d8e92))

### Continuous Integration

- **release**: Use default GITHUB_TOKEN for checkout fetch
  ([`31c7c12`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/31c7c1256cf5bd2975a6b059a9b1091981b0a8a3))

- **release**: Use GH_TOKEN secret for checkout and semantic-release
  ([`83af92e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/83af92e08edaf214547a6a7396ce178c75b2bc89))

### Features

- **admin-feedback**: Add hard-delete for rejected feedback entries
  ([`8d6f004`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8d6f0041f02c9898452b726fc1d504fb94f4912a))

- **dashboard**: Bulk-delete rejected feedback via row checkboxes
  ([`a01fc40`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a01fc4067e7e4aeca7f1fefb8de0469e2eb43592))

- **dashboard**: Show feedback metadata drawer section
  ([`f6fbe96`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f6fbe96a4242d397f0ef4d33aff6efb081c525e3))

- **feedback**: Add pluggable metadata enrichment endpoint
  ([`3cdf789`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/3cdf789dc4960f426a98f0c936795f9e3c6adfc8))

- **plugin**: Make startup()/shutdown() idempotent, document lifespan pattern
  ([`fdb0b98`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/fdb0b981ebf8137057052ff20ba93299026698e8))

### Refactoring

- **plugin**: Wire startup/shutdown into lifespan, drop on_event
  ([`82d501c`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/82d501cbebe8149b41fa3c0e36086262dc7f7f35))

### Testing

- Add negative-rated APPROVED signal test and citation_boost_node unit tests
  ([`bb3839d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/bb3839d71416e1e46076e3fe91cb5ffd488ff5c8))

- **feedback**: Scope package stubs to test run to avoid sys.modules leak
  ([`6adc47d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6adc47da463979428f3f62d9cc4080893b5a535d))

- **isolation**: Restore sys.modules in load_module to avoid leaks
  ([`679b1c8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/679b1c814fa1dd093ebbcf720500af8487ba18ee))

- **websocket**: Drop leaked autolangchat stubs before importing handler
  ([`15c3f78`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/15c3f782308efcfc260dd995ae6e524190d4abdd))


## v1.0.0 (2026-06-23)

### Chores

- **cicd**: Remove unused workflows
  ([`2b07fb2`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2b07fb2c40f071471ed03f56233994d383769000))

- **deps**: Sync requirements.txt from poetry.lock
  ([`62fa4cb`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/62fa4cb787681dcab068f5e675f2982f76d571f0))

### Features

- **dashboard**: Display full conversation history with markdown rendering
  ([`92ac3e8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/92ac3e8e4d49d4c4fab491fb9ccedf04f176e990))


## v0.3.0 (2026-06-12)

### Bug Fixes

- **tests**: Normalize whitespace in pgvector schema SQL assertion
  ([`cf86586`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/cf865864392a259271685e5ecf1228f617186b06))

- **websocket**: Add future annotations to resolve SSOSessionStore NameError
  ([`60ef03b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/60ef03b88f2b4480347b5e9bdd46a10d07aa6435))

### Chores

- Changed from base python3.14 to python3.14-slim.
  ([`637a90f`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/637a90f173e8ec667af7436dfd5f2e35f9650d8f))

- Downgrade python version from 3.15 to 3.14
  ([`35a1bea`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/35a1bea7bc76c4b898d90274d4a9caa812c7ee74))

- **deps**: Sync requirements.txt from poetry.lock
  ([`92df3f9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/92df3f900bd81417dc9c6e9e4f3c05e234c189da))

- **deps**: Sync requirements.txt from poetry.lock
  ([`31823cd`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/31823cd6dd80eaa3eb608ced248fd7ca2dfe3c3e))

- **deps**: Sync requirements.txt from poetry.lock
  ([`481e1e4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/481e1e4237332e9410a14f81dbba785a4f65a236))

- **deps**: Update github-actions-updates to v7
  ([`8943aa9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/8943aa9206775f4112bfc8d744da657c6bd0863d))

- **deps**: Update python-minor-patch
  ([`bfa291a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/bfa291ab1631848d54dd6c691ca66ac94db725fb))

- **deps**: Update python-minor-patch
  ([`4b3e391`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4b3e391e22374c738d90646c28b86c416aa20522))

### Code Style

- Fix Black formatting issues
  ([`6c32355`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6c323552ae6286c82ecf9cf67509f7b5d50fa471))

- Fix black formatting on commited files
  ([`5f8a682`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5f8a68205f5734696bd15e6b9d50797f49e5e07a))

- Fixed black lint issues on kb_postgres.py
  ([`d64674b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d64674b3d5c52b4155e45e974326e06789bfff6e))

- Lint issues fixed
  ([`4d1f720`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4d1f7207318207172aef6bbb83d3ffae479643e8))

### Continuous Integration

- **workflows**: Install all extras to resolve missing PyJWT in tests
  ([`438359a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/438359acd0c935f1f84cf383ba03a6b418cad67d))

### Features

- **chat-ui**: Lock input while waiting for assistant response
  ([`1f67aec`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1f67aec22366ac71ceee863e69a69a88b73c2f64))

- **feedback**: Expose feedback_max_history_context as explicit plugin parameter
  ([`a5591de`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a5591deba67b84b3d0a771c9858c1013de81233a))

- **feedback**: Store conversation history context window on feedback submission
  ([`3e49c2a`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/3e49c2a342110e5c3bd5bf3a86a07d3ade48270c))

### Refactoring

- DDLs for KB schemas moved into a separate .sql file
  ([`1dc68f0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1dc68f052681e91b476ac4ba58cbebb75a9752a5))

- **sso**: Make SSO dependencies optional via [sso] extras group
  ([`c685bd1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/c685bd156d7ec8f82ed0f60ba31ce5df84fa65fb))


## v0.2.1 (2026-05-26)

### Bug Fixes

- **deps**: Update dependency express to v5
  ([`f84f121`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f84f121b39f37ffd0a38692555ca97942d9f6dd7))

### Chores

- **deps**: Sync requirements.txt from poetry.lock
  ([`59551fc`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/59551fc4d6f6ecea3d21fb9f6a52f26cadd02990))

- **deps**: Sync requirements.txt from poetry.lock
  ([`aaed764`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/aaed76479961d3aefed0a19c23ff1c9ef98b894c))

- **deps**: Update dependency express to v4.22.2
  ([`ffdac83`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ffdac83c8844bc21f2499edcf03118fd7dba358c))

- **deps**: Update dependency python to 3.14
  ([`5002d2e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/5002d2e32eea4055adda6026f6972db62c51829d))

- **deps**: Update dependency swagger-jsdoc to v6.3.0
  ([`3da49b9`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/3da49b9f7e3cc3ff32346512d70a3ea46d35cd4f))

- **deps**: Update python-minor-patch
  ([`dbf8c8e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/dbf8c8e1453a2334678f5fea15c3f4a3472bf686))

- **model**: Upgrade default bedrock model to claude 4.6 sonnet
  ([`76563ad`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/76563ad6ab959ba594b14bdf0de9dadd4661d1d3))


## v0.2.0 (2026-05-20)

### Chores

- **deps**: Sync requirements.txt from poetry.lock
  ([`02a9c63`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/02a9c63db81cd4704418482abb5b4ecd6a63f9f3))

### Features

- **config**: Add generic preset variable system (phase 1)
  ([`bb26f13`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/bb26f138cd77aeb4057f8f6be6633b5e37b26ef2))

- **sso**: Add federated IdP logout with id_token_hint support
  ([`a44a816`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a44a816874e6373140166e1197eaa15e946e3d78))

### Refactoring

- Applied black litern changes to auto_bedrock_chat_fastapi/config.py
  ([`32fa579`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/32fa57985daad7e8dbe6ddcd1f49aff3fc0c0352))

- **chat-ui**: Replace variable modal with always-visible inputs
  ([`1f45573`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/1f45573aa6cb939fd81bd085eba168e27493700b))

- **preset-variables**: Remove UUID-specific validation and simplify variable inference
  ([`609b305`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/609b30532ad0d3b81cf7e25f8ce12a72235795ee))


## v0.1.3 (2026-05-08)

### Bug Fixes

- **cicd deps-sync**: Changed python version running on workflow to match Docker image python
  version (3.14 -> 3.11)
  ([`2e039b4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2e039b48bbf56b0820b3fa340d40655791cebbf5))


## v0.1.2 (2026-04-27)

### Bug Fixes

- **ci**: Normalize markers in deps-sync diff to handle poetry export variations
  ([`908b670`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/908b670918ae0d4ac4b5e0111731c0ef782a2900))

- **ci**: Normalize markers in deps-sync diff to handle poetry export variations
  ([`01f21da`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/01f21da7f56659c3dfed61322c2161f84bd6022e))

### Chores

- **deps**: Bump actions/cache from 3 to 5
  ([`b3578e4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b3578e4060e01398bbad8839ae307dd70bfda64b))

- **deps**: Bump actions/checkout from 4 to 6
  ([`71707d1`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/71707d1daf3b159e3974a1298fbf04c328a0a8c5))

- **deps**: Bump actions/setup-python from 5 to 6
  ([`d00691b`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d00691be694a9222f869b02b56e2874aa60ac27f))

- **deps**: Bump actions/upload-artifact from 4 to 7
  ([`11b1bd5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/11b1bd5df3d84e740a6de017c98dd72caacdbe3b))

- **deps**: Bump codecov/codecov-action from 3 to 6
  ([`effac26`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/effac26d9d156993ec1ce8208b36c1b4cc28e67c))

- **deps**: Bump docker/build-push-action from 4 to 7
  ([`02e3e85`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/02e3e85dec26087141cf1c84b1275819805a02d1))

- **deps**: Bump docker/setup-buildx-action from 2 to 4
  ([`bec9092`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/bec90924f71ba05ab1696ed021def7cf7a232a18))

- **deps**: Bump peaceiris/actions-gh-pages from 3 to 4
  ([`4e9cfa4`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/4e9cfa475c78a927cfa04196966bdfaf3709b2ac))

- **deps**: Changed workflow name to be more descriptive.
  ([`41e0c2e`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/41e0c2ea9fb48840aabdd43587172cd469cb5791))

- **deps**: Sync requirements.txt from poetry.lock
  ([`7c9a4f6`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7c9a4f6999c54860d158164156404b8889da9ee6))

- **deps**: Sync requirements.txt from poetry.lock
  ([`2ee1cd0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/2ee1cd0ce7e3aa0782d57c225828fe0379697c60))

- **deps**: Update dependency boto3 to v1.42.96
  ([`ffc2b94`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/ffc2b94ac955428a6d9d8092676a1787a7dbe467))

- **deps**: Update dependency highlight.js to v11.11.1
  ([`b396ac8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b396ac8fd551f14240a363f3d38301f17350ba42))

- **deps**: Update dependency nodemon to v3.1.14
  ([`30a6fd5`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/30a6fd51625119c41e02ffbb893a94410b64ea7a))

- **deps**: Update github-actions-updates
  ([`7a10b71`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/7a10b7112989be0031f03e8d70fd7b78c3043a0b))

- **deps**: Update github-actions-updates
  ([`b034cc6`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b034cc6dca48f972341a47c3e25100baf60f26cb))

- **deps**: Update python-minor-patch
  ([`fbde5b0`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/fbde5b07a21f9c09263f83f9f64bd2cfdb325c96))

### Continuous Integration

- **deps**: Add deps-sync workflow to auto-regenerate requirements.txt
  ([`e66fa76`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/e66fa76cc1388d11a21f1bcbc903aac867a6b48e))

- **deps**: Replace Dependabot with Renovate for dependency management
  ([`a89d2b2`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a89d2b2344b252da4afbbf66b56435228e11ded1))

- **deps**: Replace Dependabot with Renovate for dependency management
  ([`d515e1d`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/d515e1daae389605825d2dd2c1dd30fb4a7faefc))

- **deps-sync**: Merge poetry export into diff step to prevent empty file comparison
  ([`a35b336`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/a35b33636deff526af161f02ad340b204c42e242))

- **docs**: Added step for validating the existing of the lading page as well as linting for the
  markdown files.
  ([`f208989`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f2089899c4163673b0f16d95f6a2ed0113e20187))

- **docs**: Replace broken Sphinx workflow with wiki sync pipeline
  ([`966a620`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/966a62007db5b990557362f7108cd6b5a1a085ae))

- **docs**: Replaced 'git push' with 'git push origin HEAD:main' to ensure the push goes into the
  main branch.
  ([`538f437`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/538f43720db4c70abd00aa5a39a134211e831f2b))


## v0.1.1 (2026-04-21)

### Chores

- **readme**: Removed broken emojis from README.
  ([`19cb3af`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/19cb3af968ce2a501b9a3a81e4777d72fb94d986))

- **readme**: Update required python version specified on readme file.
  ([`6f38ddd`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/6f38ddd2e3dd0f7a1d2e9c22d67b681ffc3c168a))

- **readme**: Updated required python version reference on python badge at the top of the readme
  file.
  ([`f7c82da`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/f7c82dad9cf3a4cafd0f2146a234e9d823db0d15))

### Continuous Integration

- **deps**: Enable Dependabot and automated dependency sync checks
  ([`8084247`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/808424768d23c452d460b1b06bb5e36e6b88e170))

- **deps**: Fix CI compatibility for Python 3.10+ and coverage badge
  ([`df3b351`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/df3b351b38a0b5715c91b813dd28475ca2acca6f))

- **deps**: Pin setuptools<81 and align requirements.txt markers
  ([`fe185d8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/fe185d8ad5a1477cdf6770b56d90da31c187acd7))

### Features

- **rag**: Phase 1 complete - production-ready RAG system
  ([`b422bb8`](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/commit/b422bb8b2ee2e9a6d02a2f63c3565e4884063d17))


## v0.1.0 (2025-11-12)

- Initial Release
