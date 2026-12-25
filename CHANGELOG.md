# Changelog

## [0.4.0](https://github.com/lucharo/genimg/compare/genimg-v0.3.0...genimg-v0.4.0) (2026-12-25)


### Features

* **cli:** machine-readable output for agents ([#128](https://github.com/lucharo/genimg/issues/128)) ([7c72b79](https://github.com/lucharo/genimg/commit/7c72b79c070727febf17f709b00af982ad63e559))
* **draw:** add NB3 mask brush, RGBA cutout, layer stack, SVG export, upscale, and 1-shot pair slot ([#134](https://github.com/lucharo/genimg/issues/134)) ([dee9e17](https://github.com/lucharo/genimg/commit/dee9e17251045b2d720e4064f58ccd9ba3ab5a1f))
* **draw:** compact command bar redesign, light/dark theme, and vision hover previews ([eebd09c](https://github.com/lucharo/genimg/commit/eebd09c0faff00e97615834bf2e04617776e295b))
* generate images on a Google AI plan through the Antigravity CLI ([#149](https://github.com/lucharo/genimg/issues/149)) ([5ac69b4](https://github.com/lucharo/genimg/commit/5ac69b48b09d4e0e36f80943d76194c36c970596))
* generate through a self-hosted image server (OpenAI-compatible, e.g. stable-diffusion.cpp) ([#141](https://github.com/lucharo/genimg/issues/141)) ([cae0a4b](https://github.com/lucharo/genimg/commit/cae0a4bcc209495a54abb37557fb444f6fc05509))
* keep Gemini's text and thought summaries beside images ([#124](https://github.com/lucharo/genimg/issues/124)) ([88a756c](https://github.com/lucharo/genimg/commit/88a756ce9d1b5e3c4cacc78d4fc676d0a1095931))
* **models:** add Nano Banana 3 (gdm:nb3) and 2.1 (gdm:nb2.1) ([#118](https://github.com/lucharo/genimg/issues/118)) ([53913e5](https://github.com/lucharo/genimg/commit/53913e567b9e2d0f3c480477e9e5f4191239226f))
* **nb3:** add vision modes, upscale, custom WxH, and --example pairs ([#129](https://github.com/lucharo/genimg/issues/129)) ([efb74ba](https://github.com/lucharo/genimg/commit/efb74ba05822472a761504bed6e178dea7bd5084))


### Bug Fixes

* bound OpenAI and Azure image requests to 300 s and one retry ([#122](https://github.com/lucharo/genimg/issues/122)) ([e85e701](https://github.com/lucharo/genimg/commit/e85e70127093acac7118a7df845884223229e660))
* **cli:** clearer errors and validation ([#135](https://github.com/lucharo/genimg/issues/135)) ([4fa0596](https://github.com/lucharo/genimg/commit/4fa0596681d75e17a75dc2627988fd1b50cf1750))
* **draw:** Draw Studio works on phones and narrow windows ([#132](https://github.com/lucharo/genimg/issues/132)) ([1dfd3ea](https://github.com/lucharo/genimg/commit/1dfd3ea2eedab534e86d3d515ebc55b3b58d09f9))
* **draw:** keep PNG export on all models, sticky generate CTA, non-overlapping short layout, and narrow header wrap ([c64dbc4](https://github.com/lucharo/genimg/commit/c64dbc4ab8b409b87ff358dd31ceb3f713badf35))
* **grid:** clearer grid wording, light theme and tournament rounds ([#131](https://github.com/lucharo/genimg/issues/131)) ([56a5210](https://github.com/lucharo/genimg/commit/56a52106c3249cafad8489ca1457d6eb272d2155))
* keep home-sibling paths absolute in dry-run and history output ([#121](https://github.com/lucharo/genimg/issues/121)) ([fe1dc1d](https://github.com/lucharo/genimg/commit/fe1dc1de1fae5cebfc2d8c139dcab84dabc88bde))
* render on openai 3, which moved from httpx to httpx2 ([#147](https://github.com/lucharo/genimg/issues/147)) ([28b02ae](https://github.com/lucharo/genimg/commit/28b02ae5c98e57945b1556e647a2d67ebf14c839))
* save each output in the format its suffix names ([#145](https://github.com/lucharo/genimg/issues/145)) ([38a44ef](https://github.com/lucharo/genimg/commit/38a44ef4ecde3657aa2ceed2284fb97292c84185))


### Documentation

* add M1 Max Ideogram benchmark figures ([#143](https://github.com/lucharo/genimg/issues/143)) ([9e0513a](https://github.com/lucharo/genimg/commit/9e0513a9ecfafec18f20ee8a31a8c603a6a9993d))
* let an agent set genimg up from scratch, with Google AI Studio ([#148](https://github.com/lucharo/genimg/issues/148)) ([9ae2442](https://github.com/lucharo/genimg/commit/9ae24421006932e962cd2969bfd13a97670b5d8f))
* local and self-hosted image models (Ideogram 4.6 dev on an H100 and a Mac) ([#140](https://github.com/lucharo/genimg/issues/140)) ([d2926b5](https://github.com/lucharo/genimg/commit/d2926b55133a74d3369b90cb4010475cbb2f608a))
* **nb3:** add Nano Banana 3 vision modes guide with real CLI outputs and Draw Studio walkthrough ([#137](https://github.com/lucharo/genimg/issues/137)) ([17b0150](https://github.com/lucharo/genimg/commit/17b015063d60c9e1ef63680d35ecbc431277704b))
* self-hosted servers are supported now ([#142](https://github.com/lucharo/genimg/issues/142)) ([6bcccf9](https://github.com/lucharo/genimg/commit/6bcccf9e4f7d85ddd82a2fddd5b1ce43c0a38459))
* study native TypeScript generation in pi-genimg ([#133](https://github.com/lucharo/genimg/issues/133)) ([e60857e](https://github.com/lucharo/genimg/commit/e60857e0cd6cb215756330b8eeb4bad0bcefd2bc))

## [0.3.0](https://github.com/lucharo/genimg/compare/genimg-v0.2.0...genimg-v0.3.0) (2026-12-02)


### Features

* record each generation's cost from the API's reported usage ([#116](https://github.com/lucharo/genimg/issues/116)) ([b0b82fb](https://github.com/lucharo/genimg/commit/b0b82fbb57a9f321305b44129aa7d192cc78745b))

## [0.2.0](https://github.com/lucharo/genimg/compare/genimg-v0.1.1...genimg-v0.2.0) (2026-11-10)


### Features

* add GPT Image 2.6 models and billable token estimates ([#114](https://github.com/lucharo/genimg/issues/114)) ([7f2b916](https://github.com/lucharo/genimg/commit/7f2b916b3c52b9f65e2f1aa6fc441340bf43737a))


### Bug Fixes

* **deps:** bump certifi past the emSign CA distrust ([#110](https://github.com/lucharo/genimg/issues/110)) ([9061a45](https://github.com/lucharo/genimg/commit/9061a450fb07fff820e81503b011b6d121369a1b))


### Documentation

* **faq:** how to install the skills, and which Python versions are supported ([#106](https://github.com/lucharo/genimg/issues/106)) ([7247866](https://github.com/lucharo/genimg/commit/7247866301f5919125b6b60a40efb9b7377bfc1b))
* **skills:** genimg-infographic also fires on 'help me visualize this' ([#111](https://github.com/lucharo/genimg/issues/111)) ([286919c](https://github.com/lucharo/genimg/commit/286919c39e294bb0334e47ad661b29206a51c8f6))
* **skills:** genimg-infographic fires for any infographic or explainer image request ([#108](https://github.com/lucharo/genimg/issues/108)) ([0d27d11](https://github.com/lucharo/genimg/commit/0d27d11954e377cbacff1a939ce7e853fe8327b1))

## [0.1.1](https://github.com/lucharo/genimg/compare/genimg-v0.1.0...genimg-v0.1.1) (2026-09-25)


### Bug Fixes

* post-release RoboRev findings (prompt guard, setup profiles, model probes, history, grid, draw, docs) ([#105](https://github.com/lucharo/genimg/issues/105)) ([adae9d1](https://github.com/lucharo/genimg/commit/adae9d19d9c0352ba334233250e225952b52dd1f))


### Documentation

* FAQ and maintainer answers from the launch-day questions ([#104](https://github.com/lucharo/genimg/issues/104)) ([3e61340](https://github.com/lucharo/genimg/commit/3e613409524ff4f1bee78667b7f03de2f27875b9))
* link previews show the robot painter logo instead of the typeset card ([#102](https://github.com/lucharo/genimg/issues/102)) ([60b0317](https://github.com/lucharo/genimg/commit/60b0317564b67d2e181ac2fc75451621b4e8e7a3))

## 0.1.0 (2026-09-25)


### Features

* add GenIMG infographic skill ([#29](https://github.com/lucharo/genimg/issues/29)) ([981c499](https://github.com/lucharo/genimg/commit/981c499de5ea5e4f62cd6270c285e5c31d918b1e))
* add GPT Image 2.5 and subscription image generation ([#33](https://github.com/lucharo/genimg/issues/33)) ([eac337c](https://github.com/lucharo/genimg/commit/eac337c3714fec81ae0835d3b14701f49ad6bf19))
* add image-to-app workflow skill ([e18d552](https://github.com/lucharo/genimg/commit/e18d55293c06f4ef844e9c7e796cedd3b4561223))
* add interactive generation history browser ([30e39d3](https://github.com/lucharo/genimg/commit/30e39d3d62198840f7e65a35c7fff6e088c320f6))
* **auth:** surface preflight readiness in `genimg auth` ([a1faa70](https://github.com/lucharo/genimg/commit/a1faa70b93e1641ad8903ce19d6090ad25982599))
* automate infographic design choices ([#30](https://github.com/lucharo/genimg/issues/30)) ([68307dd](https://github.com/lucharo/genimg/commit/68307dd502265e9a5b9f413ee87522427122acf8))
* **cli:** codex-rescue ergonomic pass ([51fc65f](https://github.com/lucharo/genimg/commit/51fc65f6aa412e15601de39687259984691d1727))
* **draw:** --host serves the Studio to an iPad over Tailscale or Wi-Fi ([#64](https://github.com/lucharo/genimg/issues/64)) ([4b60688](https://github.com/lucharo/genimg/commit/4b60688e8fccc71276473434ec5b56af4ad90419))
* **draw:** add `genimg draw` studio (web canvas → genimg) ([#16](https://github.com/lucharo/genimg/issues/16)) ([6c2a1d4](https://github.com/lucharo/genimg/commit/6c2a1d4890748f90fe5e6f05c9d9b653e65eb223))
* **draw:** improve Studio model and prompt controls ([#26](https://github.com/lucharo/genimg/issues/26)) ([9ba907a](https://github.com/lucharo/genimg/commit/9ba907af5ef943011b3f61c9f5395effde8fb3c4))
* embed metadata into PNGs; rework grid metadata layout ([5b88003](https://github.com/lucharo/genimg/commit/5b880035f6a68699d05828547c3f38cc3a999887)), closes [#8](https://github.com/lucharo/genimg/issues/8)
* **grid:** metadata panel + carousel view in HTML grid ([ef68475](https://github.com/lucharo/genimg/commit/ef684753fff9c2a3e455c1e33cca49d8ca92a686))
* **grid:** persist view, prompt, and carousel index in URL params ([1207c87](https://github.com/lucharo/genimg/commit/1207c873de99bd5883d1d1d1a58fdd84dc1ec39f))
* **grid:** pick a winner or top 3 with a pairwise image tournament ([#66](https://github.com/lucharo/genimg/issues/66)) ([c91e97d](https://github.com/lucharo/genimg/commit/c91e97d76ae19329e8a0bec5ccd615b1debd9b28))
* initial release of genimg multi-provider image CLI ([4f2ea9b](https://github.com/lucharo/genimg/commit/4f2ea9bfbb3422a77d042daf50983646135b0e9a))
* **setup:** rewrite wizard — detect, fetch, validate, save ([8f63916](https://github.com/lucharo/genimg/commit/8f639166ac3b26cf92a1945cf569005937984785))
* sharpen history previews and add yank shortcuts ([146942c](https://github.com/lucharo/genimg/commit/146942c9eedae0a5e3e2a2e2bd8d1880d42ac060))
* **skills:** add genimg-visual-exploration and genimg-visual-review ([#67](https://github.com/lucharo/genimg/issues/67)) ([6a6750b](https://github.com/lucharo/genimg/commit/6a6750b5edad6b2e01588e9dbab0718eab6b03ea)), closes [#23](https://github.com/lucharo/genimg/issues/23)
* **skills:** image-to-app interview loop, genimg-preferences, drop agent-refinement ([#56](https://github.com/lucharo/genimg/issues/56)) ([765127e](https://github.com/lucharo/genimg/commit/765127e6a035d13065938a42ce577a74786a26ec))


### Bug Fixes

* address roborev [#1153](https://github.com/lucharo/genimg/issues/1153) findings (3 correctness bugs) ([cbe0ca2](https://github.com/lucharo/genimg/commit/cbe0ca2ed074f5027598b82899b95a44ce177d61))
* address roborev [#1154](https://github.com/lucharo/genimg/issues/1154) findings (OpenAI size correctness) ([78c22b2](https://github.com/lucharo/genimg/commit/78c22b2158dfb7cb2bdf8b2a4b32aaa93e1651cb))
* address roborev [#1155](https://github.com/lucharo/genimg/issues/1155) (implicit-1K aspect validation gap) ([cca2922](https://github.com/lucharo/genimg/commit/cca292231d8fe0ec712edf85fd40d6622b3abe71))
* address roborev [#2871](https://github.com/lucharo/genimg/issues/2871) findings ([0b69b11](https://github.com/lucharo/genimg/commit/0b69b114d55418d0977d8119eb2cdb2304e85dcd))
* address roborev [#2872](https://github.com/lucharo/genimg/issues/2872) — auth_info endpoint mislabel for native config ([3d3d3f0](https://github.com/lucharo/genimg/commit/3d3d3f0acdfacc9d158d3e76f1169bd258ee89cb))
* address roborev [#2874](https://github.com/lucharo/genimg/issues/2874) findings ([9313331](https://github.com/lucharo/genimg/commit/93133319ca81ae2a1b05db68949893111ad09639))
* address roborev [#2875](https://github.com/lucharo/genimg/issues/2875) — drop misleading HTML cost footer too ([8dd1df4](https://github.com/lucharo/genimg/commit/8dd1df46e5584b852fc5b5ee6c4cf6eed1582eb5))
* address roborev findings before 0.1.0 ([#69](https://github.com/lucharo/genimg/issues/69)) ([606e679](https://github.com/lucharo/genimg/commit/606e679c3bf7bbc790d230229309d1281320e468))
* bundled recipes from a clean config; align docs with the CLI contract ([#50](https://github.com/lucharo/genimg/issues/50)) ([3ef4104](https://github.com/lucharo/genimg/commit/3ef4104eea9b1113c84a31a763e9a615d4338ce2)), closes [#42](https://github.com/lucharo/genimg/issues/42)
* **ci:** drop the duplicate workflow_dispatch key that broke the docs workflow ([#101](https://github.com/lucharo/genimg/issues/101)) ([df27dd1](https://github.com/lucharo/genimg/commit/df27dd14d0c003fbe7562f43f177164679a1dd08))
* **cli:** release-blocking fixes from the 0.1.0 CLI UX audit ([#99](https://github.com/lucharo/genimg/issues/99)) ([1584678](https://github.com/lucharo/genimg/commit/15846787bd096cf3a16583e88ca3018f7b815911))
* **cost:** price GPT Image 2 and 2.5 from OpenAI's token calculator ([#46](https://github.com/lucharo/genimg/issues/46)) ([327e98c](https://github.com/lucharo/genimg/commit/327e98cd2628b64dc91b81cb1ed905f6a24512d9))
* **docs:** make the header search trigger readable in the light theme ([#47](https://github.com/lucharo/genimg/issues/47)) ([a4a867b](https://github.com/lucharo/genimg/commit/a4a867bd00667645131acd82cd80cd2727c923ea)), closes [#41](https://github.com/lucharo/genimg/issues/41)
* **draw:** keep Generate reachable when the prompt expands ([#48](https://github.com/lucharo/genimg/issues/48)) ([923da4b](https://github.com/lucharo/genimg/commit/923da4b7365a509f11f7d7ae3232d9fd429f28a2)), closes [#40](https://github.com/lucharo/genimg/issues/40)
* **draw:** keep the canvas centred when the Generated panel opens or closes ([#97](https://github.com/lucharo/genimg/issues/97)) ([46b930b](https://github.com/lucharo/genimg/commit/46b930bc85197dfa77a462f0f4f3fa2e05040402))
* **draw:** restore generation lifecycle ([b9dcf53](https://github.com/lucharo/genimg/commit/b9dcf532a97f798ee2850792e0aa8409e8a4c172))
* **draw:** send only CLI-valid controls; Auto on Codex sends no aspect ([#86](https://github.com/lucharo/genimg/issues/86)) ([6e3179f](https://github.com/lucharo/genimg/commit/6e3179f98d699508cecfb86bea9b6bde3472b05e))
* **draw:** stop Draw Studio losing work or changing size unasked ([#96](https://github.com/lucharo/genimg/issues/96)) ([79ac59d](https://github.com/lucharo/genimg/commit/79ac59d8ee1486749ccb86f35a8b642d941c84bf))
* **genimg:** declare click dep and cap typer&lt;0.26 for default-command routing ([#11](https://github.com/lucharo/genimg/issues/11)) ([3c74368](https://github.com/lucharo/genimg/commit/3c743682808625f6895981435f6ae24d9cd65eb0))
* **grid:** accept folders and refuse non-image files with a one-line error ([#94](https://github.com/lucharo/genimg/issues/94)) ([50438dc](https://github.com/lucharo/genimg/commit/50438dc9281260be08d1c5d872dd29dacdd86bfe))
* **grid:** add a viewport meta tag so the mobile tournament layout applies on phones ([#92](https://github.com/lucharo/genimg/issues/92)) ([4c8e4ad](https://github.com/lucharo/genimg/commit/4c8e4ade1e5fc6c7f8abcd67c7f50349f84ccffe))
* **grid:** HTML-escape label/src/filename in grid cards ([58cdac9](https://github.com/lucharo/genimg/commit/58cdac9961189329305d1208896e66a8c89a6f51))
* **metadata:** preserve existing PNG text chunks when embedding ([19dea99](https://github.com/lucharo/genimg/commit/19dea99ba4d2e975b6e67fbd36f360d5b30c2166))
* **models:** allow --thinking on nb2-lite, hold GPT Image 1.x to 1024x1024 ([#81](https://github.com/lucharo/genimg/issues/81)) ([2506c1c](https://github.com/lucharo/genimg/commit/2506c1c74fa23303248106b7dc41c3f6d3675f59))
* prepare v0.1.0 release core ([#31](https://github.com/lucharo/genimg/issues/31)) ([4a2ccbf](https://github.com/lucharo/genimg/commit/4a2ccbf986a96362edbb41c61d1eba4708cffd00))
* preserve metadata when grid render fails ([f6ece5a](https://github.com/lucharo/genimg/commit/f6ece5aa1ef27beacd6b670459228a30d2756356))
* render history help key labels literally ([f0b7b19](https://github.com/lucharo/genimg/commit/f0b7b195396fb7cc242e2c39e1d87db8baedfaf5))
* **setup:** drop Rich markup from questionary choice labels ([ae0dc78](https://github.com/lucharo/genimg/commit/ae0dc78addf36fc6f75184f0269a1a590542822f))
* **setup:** show concrete env var + masked value per choice ([b7a7112](https://github.com/lucharo/genimg/commit/b7a71124d0083b68c9ad6e78f2e8831c0545b189))
* **setup:** show the [profiles.NAME] table in the wizard's summary ([#84](https://github.com/lucharo/genimg/issues/84)) ([ccf15f5](https://github.com/lucharo/genimg/commit/ccf15f5758de5d94d93970cb909b9d732a5e1cc1))
* **skill:** strip YAML frontmatter before passing infographic prompt to genimg ([179ba58](https://github.com/lucharo/genimg/commit/179ba58d429bdb3c8cc8655d11f240246c2c876e))


### Documentation

* add a choosing-a-model page with cost and speed Pareto charts ([#63](https://github.com/lucharo/genimg/issues/63)) ([37d92e1](https://github.com/lucharo/genimg/commit/37d92e1d2d1955bb62b2deda133f0a6bc53582a6))
* add collapsible terminal demos of a real run, setup and a dry run ([#74](https://github.com/lucharo/genimg/issues/74)) ([eaf2b6d](https://github.com/lucharo/genimg/commit/eaf2b6d3b6ddb0acc909bf05b9b445a421f45b36))
* add model-specific options reference ([#76](https://github.com/lucharo/genimg/issues/76)) ([a1a28eb](https://github.com/lucharo/genimg/commit/a1a28ebbda4b52838697c40e055da41856f09fa6))
* add Open Graph and Twitter card tags for link previews ([#88](https://github.com/lucharo/genimg/issues/88)) ([0b69b54](https://github.com/lucharo/genimg/commit/0b69b546a548aebc55162ecfc2d150bbbd3e98a6))
* clarify how to get the most output variety ([#20](https://github.com/lucharo/genimg/issues/20)) ([500d4ad](https://github.com/lucharo/genimg/commit/500d4adc8383edc89ac9662de305fe17b8ab8da7))
* **cli:** drop stale built-in-default references from help strings ([#19](https://github.com/lucharo/genimg/issues/19)) ([78253c3](https://github.com/lucharo/genimg/commit/78253c360293fe517178b1eb342b4d484e4a7382))
* colour shell commands and flags, short CLI TOC labels, tighter iPad section ([#89](https://github.com/lucharo/genimg/issues/89)) ([83a9973](https://github.com/lucharo/genimg/commit/83a9973d775e636d953a6bb0b17eeb5e32d2c6bb))
* credit kenn-io's agent-native tools in the intro ([#59](https://github.com/lucharo/genimg/issues/59)) ([17a74e7](https://github.com/lucharo/genimg/commit/17a74e7e586ea805879a6841af4ae2c9033dea30))
* distinguish provider and CLI timing ([38e3b2e](https://github.com/lucharo/genimg/commit/38e3b2e396f67a5652f01e4bdec2e1919201cd3b))
* **draw:** drop the DrawPen line; it annotates screens for presentations, not the Studio ([#91](https://github.com/lucharo/genimg/issues/91)) ([5d7f632](https://github.com/lucharo/genimg/commit/5d7f632f339ce90b58ee9aaf5d179458af27ec7b))
* **draw:** iPad clip shows draw-don't-write: a drawn hat, no prompt, one Generate ([#93](https://github.com/lucharo/genimg/issues/93)) ([52486de](https://github.com/lucharo/genimg/commit/52486dec8c05f688e39d22e4c564f4da0ede755e))
* **draw:** lead with a real sketch-to-result Generate ([#62](https://github.com/lucharo/genimg/issues/62)) ([283c542](https://github.com/lucharo/genimg/commit/283c542807000e9e24ef0beaad93deb82fc4c96a))
* **draw:** re-record the iPad clip with the canvas staying centred when the panel opens ([#98](https://github.com/lucharo/genimg/issues/98)) ([904b661](https://github.com/lucharo/genimg/commit/904b6613becaae10154fcd4a0429a5e6c4a43511))
* explain Draw Studio and iPad workflow ([3ca655d](https://github.com/lucharo/genimg/commit/3ca655d744930e7e6172c7214307be4cca952f01))
* **faq:** fix the release-workflow link after the FAQ move ([fb131a5](https://github.com/lucharo/genimg/commit/fb131a540056be167070932a27ca293916aa2229))
* fix Imagen-misleading wording in cheat-sheet ([#21](https://github.com/lucharo/genimg/issues/21)) ([a5e79f7](https://github.com/lucharo/genimg/commit/a5e79f75d2a3a15f01583bf3ad9b8d4f31bab81f))
* give each CLI verb its own section in the reference ([#85](https://github.com/lucharo/genimg/issues/85)) ([e43b974](https://github.com/lucharo/genimg/commit/e43b9743e6264b68a83252d63472e5ad18963df1))
* **guide:** explain parallel takes and Gemini batch mode on Diverse images ([#87](https://github.com/lucharo/genimg/issues/87)) ([a035c89](https://github.com/lucharo/genimg/commit/a035c8935fb21271657c19c1b38ed098c7dc1d4d))
* **guide:** trim diverse images, input images and Codex pages ([#53](https://github.com/lucharo/genimg/issues/53)) ([d1249bb](https://github.com/lucharo/genimg/commit/d1249bbbf3586d4b6fb8a44012c3647d11a56427))
* inline chart sources and plot each scored setting ([#80](https://github.com/lucharo/genimg/issues/80)) ([ea5d5c4](https://github.com/lucharo/genimg/commit/ea5d5c408b7a2a87f1ab5ac2f4d9b27796f59445))
* landscape iPad clip of Draw Studio in place of the portrait screenshot ([#90](https://github.com/lucharo/genimg/issues/90)) ([29c18da](https://github.com/lucharo/genimg/commit/29c18da97a1cfaf6af0fb03cee099d00d2f20207))
* lead model options with the differences, open the grid demo in grid view ([#82](https://github.com/lucharo/genimg/issues/82)) ([ac1ad6d](https://github.com/lucharo/genimg/commit/ac1ad6df56678deb3f04e024cd90cb7b733ecc08))
* lead sections with the reader impact, ✅/❌ in support tables ([#83](https://github.com/lucharo/genimg/issues/83)) ([56ed426](https://github.com/lucharo/genimg/commit/56ed426381852bc53267ab802ab9d640f95a2d70))
* link the intro to models, review tool, studio and skills; centre lone images ([#75](https://github.com/lucharo/genimg/issues/75)) ([b67af20](https://github.com/lucharo/genimg/commit/b67af20ac5afaebb71ba5b473d7bc523be7ca92c))
* **metadata:** note Pillow re-save drops C2PA chunks; use as_uri for grid open ([ffc5d05](https://github.com/lucharo/genimg/commit/ffc5d05be8f390eee2fdb1df29bbdd1a9ae719de))
* **models:** long flag names and a fresh long-flag dry-run capture ([#79](https://github.com/lucharo/genimg/issues/79)) ([1c686aa](https://github.com/lucharo/genimg/commit/1c686aa4425cadd9d565f97036d271db27b77676))
* one getting started page, and a shorter home, README and agents page ([#55](https://github.com/lucharo/genimg/issues/55)) ([3a525c8](https://github.com/lucharo/genimg/commit/3a525c82dedce308a49e742d529047421450284a))
* preserve visual diagnosis and ticketed handoff ([#45](https://github.com/lucharo/genimg/issues/45)) ([dfd2d65](https://github.com/lucharo/genimg/commit/dfd2d65e72522617bc4619860565bb693912ae83))
* refresh README for v0.2.0 surface ([e230476](https://github.com/lucharo/genimg/commit/e2304768185dbbb1c9ad6188446df68721989ae4))
* serve the docs at genimg.luischav.es ([#71](https://github.com/lucharo/genimg/issues/71)) ([d41a581](https://github.com/lucharo/genimg/commit/d41a58198fbce24033c85cc09ca8c618d506e680))
* **skill:** -q on gdm models is rejected by the CLI, not silently ignored ([9705e2b](https://github.com/lucharo/genimg/commit/9705e2b7c28a2a740465a97a871723699b61b666))
* **skill:** add a generation flag table so agents stop parsing --help ([#35](https://github.com/lucharo/genimg/issues/35)) ([50f8858](https://github.com/lucharo/genimg/commit/50f8858f412fff4a69b8dd9c5895264d9944817a))
* **skill:** add diagram/infographic guidance; gemini &gt; gpt-image-2 for structure ([224e178](https://github.com/lucharo/genimg/commit/224e178a8a84afdb2ec97774cbe74f014cc9e0e0))
* **skill:** add reviewing & sharing-results section ([5d8cddd](https://github.com/lucharo/genimg/commit/5d8cddd41c7da757050475a2f755eba76e5c3255))
* **skill:** background-open option + grid metadata note ([2ac7086](https://github.com/lucharo/genimg/commit/2ac7086f4292eed84adccfa7787517637f7f6f0e))
* **skill:** correct default model — gdm:nb2, not oai:gi2 ([6945a78](https://github.com/lucharo/genimg/commit/6945a78278445af286b793f17edde41ca91007c3))
* **skill:** matting solidify, sprite-sheet slicing, style-lock patterns ([5202e7a](https://github.com/lucharo/genimg/commit/5202e7a36592ae6a04e0440de1461917fd4478ec))
* **skills:** writing-for-agents pass ([#70](https://github.com/lucharo/genimg/issues/70)) ([e362b54](https://github.com/lucharo/genimg/commit/e362b54f4afa53dc3a1f161bc6f48bbafa54c2ae))
* split the FAQ and maintainer docs by reader ([#54](https://github.com/lucharo/genimg/issues/54)) ([eed0f61](https://github.com/lucharo/genimg/commit/eed0f61d5ce8647d0d17496d0d3585766244a7db))
* strengthen image-to-app evidence ladder ([128a848](https://github.com/lucharo/genimg/commit/128a8487596032ebf5726db979a296f5fe3685f5))
* use long flag names in examples ([#78](https://github.com/lucharo/genimg/issues/78)) ([9906178](https://github.com/lucharo/genimg/commit/990617867296f7c13dcbf9b19cf24d702d956927))
* verify first-image output and release readiness ([#38](https://github.com/lucharo/genimg/issues/38)) ([a9fb227](https://github.com/lucharo/genimg/commit/a9fb22778936b3b27c7a7ea7fca84781c95b4150))
* Visual tools section with real grid and Draw Studio screenshots ([#60](https://github.com/lucharo/genimg/issues/60)) ([783dc57](https://github.com/lucharo/genimg/commit/783dc5757d628266bbc239896d62686c712b6383))
* Zensical documentation site and README landing page ([#36](https://github.com/lucharo/genimg/issues/36)) ([cd0828f](https://github.com/lucharo/genimg/commit/cd0828f8bdefbe78d57b40bdb641849594c7d820))
