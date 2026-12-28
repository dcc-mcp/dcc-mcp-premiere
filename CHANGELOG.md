# Changelog

All notable changes to this project will be documented in this file.

## [0.13.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.12.0...v0.13.0) (2026-12-28)


### Features

* move clips atomically between existing Premiere tracks ([8238b75](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/8238b7598fb074a78c7835db9a70606743b527b3))
* move explicit Premiere clips to empty tracks in one transaction ([b97c28c](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/b97c28c3aa84ef38371156d187eac065ce146b53))
* support opt-in ripple removal for aligned Premiere clips ([#78](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/78)) ([865a481](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/865a48178831d69e57fccd1983cbe4aec0f17289))


### Bug Fixes

* allow disjoint clips on Premiere cross-track destinations ([cd18213](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/cd1821395a863e914cf4431c9f821a263df3d78f))
* keep Premiere relink items out of the verified postcondition ([2419cb5](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/2419cb57082b67ac070e42ad08f9cc102efac0d7))

## [0.12.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.11.0...v0.12.0) (2026-12-27)


### Features

* edit explicit Premiere timeline clips in one guarded batch ([9ae3adb](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/9ae3adbdd43377b3e1f52c36f5f89ab310aaaef7))
* **premiere:** expose guarded timeline clip editing tools ([7ac868b](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/7ac868bb073c090c4f26eec39be37b05a091f058))


### Bug Fixes

* **install:** handle unreported dispatch_status and format checks ([97e1395](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/97e1395d9d84105379a6ae6e04c00245068cfc61))
* **install:** keep runtime fallback fail-closed without verified host identity ([51f37df](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/51f37dfd4c48616eb4811e226e7e19d0dbab6cf0))
* **install:** separate read-only probe evidence from host identity verification ([759ae70](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/759ae7018ac1c6253137701b5225221f3d4a735d))
* **install:** verify live runtime adapter when sidecar row is missing ([9558ea5](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/9558ea59b9bed47f908acee4dd99dddb34ef034c))
* **install:** verify live runtime adapter when sidecar row is missing ([cebdc79](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/cebdc79cb93380b0e54ba68392c0b77793b4c71c))
* keep AdobePy's Premiere UXP default broker origin ([4d0079f](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/4d0079f2043f2bde4580c480d160b513e7bc2d6a))
* reject skipped Premiere tracks before insert or overwrite ([#67](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/67)) ([7407736](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/7407736edd8010d6690553388e306b0b1c510e34)), closes [#66](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/66)
* retain clip edits when host lock state is unavailable ([290ea20](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/290ea2029950eeebba70af78472c5d4f63e5fd7a))
* verify cloned playback and reject invalid Premiere track replies ([70dc413](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/70dc413dd192e282f60143a2d9bcd1ef460c6222))
* verify Premiere clip identities across affected tracks ([c6cf619](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/c6cf61936da9c16836ac67ce8079dfbbbbce775a))


### Documentation

* refresh the generated DCC Buddy host matrix pointer ([796204b](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/796204bd1f789df3a40cbe32a32205bc9d9f8632))
* refresh the generated DCC Buddy host matrix pointer ([#62](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/62)) ([4d6422a](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/4d6422a131be3f160dd645a79fce0ef57f6fa77d))

## [0.11.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.10.1...v0.11.0) (2026-12-25)


### Features

* expose source range and scaling for Premiere placements ([#59](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/59)) ([1fa295f](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/1fa295fb8a1e426b52d3731eee823253ad899b57))
* open allowlisted projects without native dialogs ([007741c](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/007741ce442ac5e6edd351d396ec3126d399b4bd))
* open projects silently and relink offline Premiere media ([1928f19](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/1928f198b4dab25cefdd53896fa7c97ab7ed43a4))
* relink offline media and verify each replacement ([53268ec](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/53268ecacd6b59c9b8318d389dc86e7417f8bfbe))


### Bug Fixes

* refuse ambiguous or stale offline media references ([4221807](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/4221807fa4ee4b509db55d86d35d5b4ed7a88593))

## [0.10.1](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.10.0...v0.10.1) (2026-12-25)


### Bug Fixes

* guard non-Windows runtime downloads inside _download_runtime ([23be4eb](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/23be4eb200c7686d69416bec3d42935128c9159f))
* reject linked runtime roots and report post-commit cleanup warnings ([4975cc2](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/4975cc2a96e85ee302e6b5e5945aa42e5b10abd5))
* support AdobePy 0.17.0 with guarded runtime upgrades ([6baca74](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/6baca749b54026a921fc4242e5e83e31d65db74d))
* support AdobePy 0.17.0 with guarded runtime upgrades ([9330a86](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/9330a86f9e1e7f404a9f3b5aab0cd27eab0284dc))

## [0.10.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.9.0...v0.10.0) (2026-12-24)


### Features

* add Premiere timeline and After Effects handoff workflow ([e26a8a3](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/e26a8a30732d75a297276292d43e3148fbd4c986))
* add Premiere timeline and After Effects handoff workflow ([9536e31](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/9536e313c9081647f44843f4b3b1428c5c9a288f)), closes [#14](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/14)


### Bug Fixes

* address timeline workflow review findings ([b927aa2](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/b927aa2e11c73cd41a1f5cb4b1954ecc1c5526e2))
* align DOM calls and clip overlap checks with adobepy contract ([6be8ed7](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/6be8ed70a68077f216173868ba3762a7dcf9fccb))
* allow adjacent sidecar clips and release DOM references ([53d3fb7](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/53d3fb7a784cb0b6d52e95079bf3ee38eb5e80a5))
* harden timeline workflow DOM, relink, sidecar and timecode handling ([a781d67](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/a781d676c5f11a8f5371aa600a43a33bed56a87c))

## [0.9.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.8.3...v0.9.0) (2026-12-23)


### Features

* **operations:** add optional expected project guards to write tools ([3565d0f](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/3565d0f2e102501ed32e458f20180cf1fcd0fdb9))
* **operations:** add optional expected project guards to write tools ([53a8a6e](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/53a8a6e077288e88d80d2fef010b3e392929648b))

## [0.8.3](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.8.2...v0.8.3) (2026-12-22)


### Bug Fixes

* **install:** normalize lifecycle verb case and declare SOP version ([#51](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/51)) ([738ca87](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/738ca879b8ab3d784c746d54471032126239ee71))

## [0.8.2](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.8.1...v0.8.2) (2026-12-20)


### Bug Fixes

* bind Premiere UI control to host process ([e7a6764](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/e7a676441e8afa4c9d80d1542a36072dc9a2d6ee))
* keep typed runtime without UI host binding ([cadd8bd](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/cadd8bdeeb4d8d1f6780f8c9f42d15f77df92ff4))
* register persistent execution bridge ([a9beabb](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/a9beabb0bd215e8ce3fe4a9b1ad6b9be60499d8d))
* register persistent execution bridge for stateful skills ([a9b2065](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/a9b20656968d130f6fbe73f60b677c4fdaa9ee0a))

## [0.8.1](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.8.0...v0.8.1) (2026-12-17)


### Bug Fixes

* **operations:** tolerate unreadable selection in inspect_project ([667ce13](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/667ce13fe021fbb746a90556b6ab854064b50029))
* **operations:** tolerate unreadable selection in inspect_project ([603440c](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/603440ce04a4852b5f5ce7afe84d4b06295bbbeb))
* **skills:** add MCP annotations to all premiere-project tools ([#47](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/47)) ([e4ade63](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/e4ade6383908e96c1ff751bfa8b2022ac499ad02))

## [0.8.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.7.1...v0.8.0) (2026-12-12)


### Features

* refresh DCC Buddy branding for Premiere Pro ([384ad9c](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/384ad9cf72e8a922a7d4ccb957163fc1785de509))
* refresh DCC Buddy branding for Premiere Pro ([7efc6b9](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/7efc6b90f98f605337d96f185edbf40a77c72382))


### Documentation

* clarify platform-specific installation paths ([782578e](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/782578e509739766106233cb1050502b8e5e7c16))

## [0.7.1](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.7.0...v0.7.1) (2026-12-11)


### Bug Fixes

* **deps:** exclude broken dcc-mcp-core 0.22.5 release ([#42](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/42)) ([2651356](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/26513560132d6154a355b7042d90129f04f497a0))
* **operations:** keep the caller's drive letter in paths handed to Premiere ([#41](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/41)) ([faf0fd7](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/faf0fd7c3f3f4314f6d2fae0870335b3bdcb38bd))

## [0.7.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.6.3...v0.7.0) (2026-12-10)


### Features

* add read-only footage interpretation frame rate tool ([#38](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/38)) ([26033ea](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/26033ea992d9b2fbe9af61dffcd51b9fc858f67d))


### Bug Fixes

* align core baseline and CLI guidance ([096c60d](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/096c60dbbcd2098d4fb6260b1480d6676e352bc2))
* **ci:** keep legacy Python jobs on supported Ubuntu ([688641d](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/688641d487ac688e808050306bb8fda713ef2961))
* **ci:** keep Python 3.9 jobs on supported Ubuntu ([25ebac9](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/25ebac9daf05079cc589311a46aef4a1b9ef52e6))
* **install:** preserve venv symlink path for --python interpreter ([4efe459](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/4efe45902214a3024b879e6a066697a09b103b64))
* **install:** preserve venv symlink path for --python interpreter ([c5877b9](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/c5877b9d2704c6b0f267759a17a7d19ead39617d))
* require DCC-MCP Core 0.22.2 ([ba2e345](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/ba2e34533a5af4956b0af8c6a293606eb96cefd5))


### Documentation

* align agent workflow and branding ([ded5b9c](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/ded5b9c18e7a58a0bad3760e06dc0c4f329f9cb8))
* align CLI guidance and core baseline ([fccf904](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/fccf9041519576434175040ea70f574e4660b0e8))
* clarify Premiere install and CLI guidance ([9f1246b](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/9f1246b545b082eeb09ab989f8c83c2e79972969))
* fix installation guide link ([a6b499f](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/a6b499fb0254b2272a24c1655a12c49a9c5948df))
* pass approved confirmation to CLI updates ([c938d82](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/c938d822ce3024c7d74bbcaa905fb91853b6cf88))
* reconcile agent workflow with current main ([cbbd38c](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/cbbd38cd6beffd0a2b3f75b13d3dfcbf3f410d12))
* refresh the generated DCC-MCP host matrix pointer ([ae69e31](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/ae69e31110c622d731b51627d25ee4731f6e3c81))
* refresh the generated DCC-MCP host matrix pointer ([74c177e](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/74c177e5ad88f3cc9d636c26788397385e50f55d))
* refresh the generated DCC-MCP host matrix pointer ([#35](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/35)) ([12bc0ac](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/12bc0acf01c0c1ba2d684f3930fd9dae0b039f44))

## [0.6.3](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.6.2...v0.6.3) (2026-10-18)


### Bug Fixes

* **deps:** pair adapter with adobepy 0.12.0 ([#27](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/27)) ([01bc213](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/01bc213e03795b4c693c5dc90b95cc5e2bcc1287))


### Documentation

* **readme:** add the generated DCC-MCP host matrix pointer ([#22](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/22)) ([5284ab2](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/5284ab29e847fbe62eec6b062201b16f296667ed))
* refresh the generated DCC-MCP host matrix pointer ([#26](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/26)) ([236bfaa](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/236bfaa4f62862ce3f0c7f747e58bfe803a14e27))

## [0.6.2](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.6.1...v0.6.2) (2026-10-02)


### Bug Fixes

* anchor the Install SOP contract on the v2 schema artifact ([#18](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/18)) ([42fa05c](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/42fa05c987e52ad4e78ab7cd7b22f3ff8982a50c))
* declare the dcc-mcp-core floor the code actually needs ([#21](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/21)) ([9caef15](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/9caef15dfdad5b23f882101c70ee1a1ca250ce5a))

## [0.6.1](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.6.0...v0.6.1) (2026-10-01)


### Bug Fixes

* emit the Install SOP report schema version, not the artifact revision ([#17](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/17)) ([b3995ff](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/b3995ffa8d2bb8cd3f00c7b1fe1c348e9cfbff5c))


### Documentation

* document Adobe debug bridge links ([#15](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/15)) ([a98feab](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/a98feab4238e43b258c89a3f896d8bff02de0349))

## [0.6.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.5.0...v0.6.0) (2026-08-25)


### Features

* add Premiere install lifecycle ([e400736](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/e4007366a8997d13bf2726853f8fe9f5f42740d2))

## [0.5.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.4.0...v0.5.0) (2026-08-12)


### Features

* ship production-ready Premiere workflows ([#7](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/7)) ([13952ae](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/13952aed11f62ce6d1242689710fb104c6dd5c92))

## [0.4.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.3.0...v0.4.0) (2026-07-16)


### Features

* default adapter instances to dynamic ports ([#4](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/4)) ([29936c0](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/29936c078542233621f406455702637b0aa6a8d5))

## [0.3.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.2.0...v0.3.0) (2026-07-14)


### Features

* use shared adobepy runtime ([#2](https://github.com/dcc-mcp/dcc-mcp-premiere/issues/2)) ([e403e06](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/e403e068f75162e15d410c6e8ec05de3fe75bbbb))

## [0.2.0](https://github.com/dcc-mcp/dcc-mcp-premiere/compare/v0.1.0...v0.2.0) (2026-07-14)


### Features

* add Premiere MCP adapter ([0cbf195](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/0cbf1957b69a0891e827686bf9027a5b7b335a23))


### Bug Fixes

* make release tests and UXP entry point robust ([f9729c4](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/f9729c440d4019d6e13e5a50aeb40369dc0e2bc8))
* use valid CI expression syntax ([3d5ba21](https://github.com/dcc-mcp/dcc-mcp-premiere/commit/3d5ba21ddfd294539d5bcee72a27fed79f60f0e8))

## [0.1.0] - 2026-07-14

### Added

- Initial Premiere Pro MCP adapter with UXP bridge and typed project tools.
