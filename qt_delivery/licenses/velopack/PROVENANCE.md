# Velopack licence texts

Read from: `velopack==1.2.161`
Read from: `VPK_SHA256=ac9be73846d9a7a76483f8684abd1503cd50703b992727429dcdc045589c5e08`

The Windows program contains `velopack.pyd` of the Python package `velopack`. `vpk` adds the
executables `Update.exe` (in the update package `Squirrel.exe`), `*_ExecutionStub.exe` and
`UtilityTracker-Setup.exe`. Source: https://github.com/velopack/velopack at tag `1.2.161`, commit
`92d6a1c91716729d449034df5c50307dcce39493`.

The crates are all normal dependencies, procedural macros included, with the `Cargo.lock` of the tag:

- `velopack.pyd`: `cargo tree --locked -e normal --target x86_64-pc-windows-msvc -p velopack_python`;
- executables: the entries under `velopack_bins` of `cargo tree --locked -e normal --target
  x86_64-win7-windows-msvc --workspace --exclude velopack_python --features windows`, as
  `.github/workflows/build-rust.yml` builds them.

The dependencies of the Rust standard library are those of `library/Cargo.lock` for these targets
(`cargo tree --locked -e normal -p std --features backtrace,panic-unwind`). `velopack.pyd` names Rust
1.98.1. The executables name only an unspecified nightly compiler; they were built on 2026-09-29. The lock
files of the nightly compilers of 2026-09-27 to 2026-09-29 and of Rust 1.100.1 are identical.

`Apache-2.0.txt` is `LICENSE-APACHE` of https://crates.io/crates/base64/0.23.1. It serves every crate
that offers Apache-2.0; none of them has a NOTICE file. `UNLICENSE.txt` and `Unicode-3.0.txt` are
identical in all crates that name them.

| Local file | Component | Licence | Source | SHA256 |
| --- | --- | --- | --- | --- |
| `LICENSE.txt` | velopack 1.2.161 | MIT | `LICENSE` of https://github.com/velopack/velopack at tag `1.2.161` | `91845db83551c877ebbb1118e0fb92e4e527290d23b995c55dcd438b3293943f` |
| `LICENSE.txt` | velopack_bins 1.2.161 | MIT | `LICENSE` of https://github.com/velopack/velopack at tag `1.2.161` | `91845db83551c877ebbb1118e0fb92e4e527290d23b995c55dcd438b3293943f` |
| `LICENSE.txt` | velopack_l18n 1.2.161 | MIT | `LICENSE` of https://github.com/velopack/velopack at tag `1.2.161` | `91845db83551c877ebbb1118e0fb92e4e527290d23b995c55dcd438b3293943f` |
| `LICENSE.txt` | velopack_python 1.2.161 | MIT | `LICENSE` of https://github.com/velopack/velopack at tag `1.2.161` | `91845db83551c877ebbb1118e0fb92e4e527290d23b995c55dcd438b3293943f` |
| `Apache-2.0.txt` | ripunzip, copied into velopack_bins | Apache-2.0 | `src/bins/src/shared/fastzip` of https://github.com/velopack/velopack at tag `1.2.161` | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `serde-aux-LICENSE.txt` | serde-aux, a macro adapted in velopack | MIT | `LICENSE` of https://github.com/iddm/serde-aux at `e34b5f86b4d9d009daee9a8673939a27365416c0`; Velopack does not name the version | `00b36ae55dee31d9e9f424adc93cf660616bd327d406240bfb6a38a2a3f4adfd` |
| `Apache-2.0.txt` | adler2 2.0.1 | Apache-2.0 | https://crates.io/crates/adler2/2.0.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `UNLICENSE.txt` | aho-corasick 1.1.5 | Unlicense | https://crates.io/crates/aho-corasick/1.1.5 | `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c` |
| `Apache-2.0.txt` | aligned 0.4.3, only the executables | Apache-2.0 | https://crates.io/crates/aligned/0.4.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | anstream 1.0.0, only the executables | Apache-2.0 | https://crates.io/crates/anstream/1.0.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | anstyle 1.0.14, only the executables | Apache-2.0 | https://crates.io/crates/anstyle/1.0.14 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | anstyle-parse 1.0.0, only the executables | Apache-2.0 | https://crates.io/crates/anstyle-parse/1.0.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | anstyle-query 1.1.5, only the executables | Apache-2.0 | https://crates.io/crates/anstyle-query/1.1.5 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | anstyle-wincon 3.0.11, only the executables | Apache-2.0 | https://crates.io/crates/anstyle-wincon/3.0.11 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | anyhow 1.0.104 | Apache-2.0 | https://crates.io/crates/anyhow/1.0.104 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | arc-swap 1.9.2, only `velopack.pyd` | Apache-2.0 | https://crates.io/crates/arc-swap/1.9.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | as-slice 0.2.1, only the executables | Apache-2.0 | https://crates.io/crates/as-slice/0.2.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | base64 0.23.1 | Apache-2.0 | https://crates.io/crates/base64/0.23.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | bitflags 2.13.2 | Apache-2.0 | https://crates.io/crates/bitflags/2.13.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | block-buffer 0.12.1 | Apache-2.0 | https://crates.io/crates/block-buffer/0.12.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | bumpalo 3.20.3 | Apache-2.0 | https://crates.io/crates/bumpalo/3.20.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | bytemuck 1.25.2, only the executables | Apache-2.0 | https://crates.io/crates/bytemuck/1.25.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `UNLICENSE.txt` | byteorder-lite 0.1.0, only the executables | Unlicense | https://crates.io/crates/byteorder-lite/0.1.0 | `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c` |
| `bytes-LICENSE.txt` | bytes 1.12.1 | MIT | `LICENSE` of https://crates.io/crates/bytes/1.12.1 | `45f522cacecb1023856e46df79ca625dfc550c94910078bd8aec6e02880b3d42` |
| `Apache-2.0.txt` | cfg-if 1.0.5 | Apache-2.0 | https://crates.io/crates/cfg-if/1.0.5 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | chacha20 0.10.2 | Apache-2.0 | https://crates.io/crates/chacha20/0.10.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | chrono 0.4.45, only the executables | Apache-2.0 | https://crates.io/crates/chrono/0.4.45 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | clap 4.6.7, only the executables | Apache-2.0 | https://crates.io/crates/clap/4.6.7 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | clap_builder 4.6.7, only the executables | Apache-2.0 | https://crates.io/crates/clap_builder/4.6.7 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | clap_derive 4.6.7, only the executables | Apache-2.0 | https://crates.io/crates/clap_derive/4.6.7 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | clap_lex 1.1.1, only the executables | Apache-2.0 | https://crates.io/crates/clap_lex/1.1.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `color_quant-LICENSE.txt` | color_quant 1.1.0, only the executables | MIT | `LICENSE` of https://crates.io/crates/color_quant/1.1.0 | `592dc80f1a865d20d61a2006a2d29ce34a2bc28cd7e868ab300fdeed6da154ca` |
| `Apache-2.0.txt` | colorchoice 1.0.5, only the executables | Apache-2.0 | https://crates.io/crates/colorchoice/1.0.5 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | const-oid 0.10.2 | Apache-2.0 | https://crates.io/crates/const-oid/0.10.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cpufeatures 0.3.1 | Apache-2.0 | https://crates.io/crates/cpufeatures/0.3.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | crc32fast 1.5.2 | Apache-2.0 | https://crates.io/crates/crc32fast/1.5.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | crossbeam-deque 0.8.8, only the executables | Apache-2.0 | https://crates.io/crates/crossbeam-deque/0.8.8 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | crossbeam-epoch 0.9.21, only the executables | Apache-2.0 | https://crates.io/crates/crossbeam-epoch/0.9.21 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | crossbeam-utils 0.8.23, only the executables | Apache-2.0 | https://crates.io/crates/crossbeam-utils/0.8.23 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | crypto-common 0.2.2 | Apache-2.0 | https://crates.io/crates/crypto-common/0.2.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cvt 0.1.2, only the executables | Apache-2.0 | https://crates.io/crates/cvt/0.1.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | deranged 0.5.8 | Apache-2.0 | https://crates.io/crates/deranged/0.5.8 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | derivative 2.2.0 | Apache-2.0 | https://crates.io/crates/derivative/2.2.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | digest 0.11.3 | Apache-2.0 | https://crates.io/crates/digest/0.11.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | displaydoc 0.2.7 | Apache-2.0 | https://crates.io/crates/displaydoc/0.2.7 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | document-features 0.2.12, only the executables | Apache-2.0 | https://crates.io/crates/document-features/0.2.12 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | either 1.18.0, only the executables | Apache-2.0 | https://crates.io/crates/either/1.18.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | equivalent 1.0.2 | Apache-2.0 | https://crates.io/crates/equivalent/1.0.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | fast_image_resize 6.1.0, only the executables | Apache-2.0 | https://crates.io/crates/fast_image_resize/6.1.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | fdeflate 0.3.7, only the executables | Apache-2.0 | https://crates.io/crates/fdeflate/0.3.7 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | flate2 1.1.10 | Apache-2.0 | https://crates.io/crates/flate2/1.1.10 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | fluent 0.17.0, only the executables | Apache-2.0 | https://crates.io/crates/fluent/0.17.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | fluent-bundle 0.16.0, only the executables | Apache-2.0 | https://crates.io/crates/fluent-bundle/0.16.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | fluent-langneg 0.13.1, only the executables | Apache-2.0 | https://crates.io/crates/fluent-langneg/0.13.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | fluent-langneg 0.14.2, only the executables | Apache-2.0 | https://crates.io/crates/fluent-langneg/0.14.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | fluent-syntax 0.12.0, only the executables | Apache-2.0 | https://crates.io/crates/fluent-syntax/0.12.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | form_urlencoded 1.2.2 | Apache-2.0 | https://crates.io/crates/form_urlencoded/1.2.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | fs_at 0.2.1, only the executables | Apache-2.0 | https://crates.io/crates/fs_at/0.2.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `fs_extra-LICENSE.txt` | fs_extra 1.3.0, only the executables | MIT | `LICENSE` of https://crates.io/crates/fs_extra/1.3.0 | `251ea8ccb1205ce5fa847d6e264d6b6753af62de2cecf2fd9abc0eb02c7c83fc` |
| `Apache-2.0.txt` | getrandom 0.2.17 | Apache-2.0 | https://crates.io/crates/getrandom/0.2.17 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | getrandom 0.4.3 | Apache-2.0 | https://crates.io/crates/getrandom/0.4.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | gif 0.14.2, only the executables | Apache-2.0 | https://crates.io/crates/gif/0.14.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | glob 0.3.4 | Apache-2.0 | https://crates.io/crates/glob/0.3.4 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | hashbrown 0.17.1 | Apache-2.0 | https://crates.io/crates/hashbrown/0.17.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | heck 0.5.0 | Apache-2.0 | https://crates.io/crates/heck/0.5.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | http 1.5.0 | Apache-2.0 | https://crates.io/crates/http/1.5.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | httparse 1.10.1 | Apache-2.0 | https://crates.io/crates/httparse/1.10.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | hybrid-array 0.4.15 | Apache-2.0 | https://crates.io/crates/hybrid-array/0.4.15 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Unicode-3.0.txt` | icu_collections 2.3.0 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_collections/2.3.0 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_locale_core 2.3.0 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_locale_core/2.3.0 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_locid 1.5.0, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_locid/1.5.0 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_locid_transform 1.5.0, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_locid_transform/1.5.0 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_locid_transform_data 1.5.1, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_locid_transform_data/1.5.1 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_normalizer 2.3.0 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_normalizer/2.3.0 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_normalizer_data 2.3.0 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_normalizer_data/2.3.0 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_properties 2.3.0 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_properties/2.3.0 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_properties_data 2.3.0 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_properties_data/2.3.0 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_provider 1.5.0, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_provider/1.5.0 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_provider 2.3.1 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_provider/2.3.1 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | icu_provider_macros 1.5.0, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/icu_provider_macros/1.5.0 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Apache-2.0.txt` | idna 1.1.0 | Apache-2.0 | https://crates.io/crates/idna/1.1.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | idna_adapter 1.2.2 | Apache-2.0 | https://crates.io/crates/idna_adapter/1.2.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | image 0.25.10, only the executables | Apache-2.0 | https://crates.io/crates/image/0.25.10 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | indexmap 2.14.2 | Apache-2.0 | https://crates.io/crates/indexmap/2.14.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | intl-memoizer 0.5.3, only the executables | Apache-2.0 | https://crates.io/crates/intl-memoizer/0.5.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | intl_pluralrules 7.0.2, only the executables | Apache-2.0 | https://crates.io/crates/intl_pluralrules/7.0.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | is_terminal_polyfill 1.70.2, only the executables | Apache-2.0 | https://crates.io/crates/is_terminal_polyfill/1.70.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | itoa 1.0.18 | Apache-2.0 | https://crates.io/crates/itoa/1.0.18 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | lazy_static 1.5.0 | Apache-2.0 | https://crates.io/crates/lazy_static/1.5.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | libc 0.2.189 | Apache-2.0 | https://crates.io/crates/libc/0.2.189 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `libloading-LICENSE.txt` | libloading 0.9.0, only the executables | ISC | `LICENSE` of https://crates.io/crates/libloading/0.9.0 | `b29f8b01452350c20dd1af16ef83b598fea3053578ccc1c7a0ef40e57be2620f` |
| `Unicode-3.0.txt` | litemap 0.7.5, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/litemap/0.7.5 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | litemap 0.8.3 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/litemap/0.8.3 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Apache-2.0.txt` | litrs 1.0.0, only the executables | Apache-2.0 | https://crates.io/crates/litrs/1.0.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | log 0.4.34 | Apache-2.0 | https://crates.io/crates/log/0.4.34 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | log-panics 2.1.0 | Apache-2.0 | https://crates.io/crates/log-panics/2.1.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `UNLICENSE.txt` | memchr 2.8.3 | Unlicense | https://crates.io/crates/memchr/2.8.3 | `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c` |
| `Apache-2.0.txt` | memmap2 0.9.11, only the executables | Apache-2.0 | https://crates.io/crates/memmap2/0.9.11 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | miniz_oxide 0.8.9, only the executables | Apache-2.0 | https://crates.io/crates/miniz_oxide/0.8.9 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | miniz_oxide 0.9.1 | Apache-2.0 | https://crates.io/crates/miniz_oxide/0.9.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | moxcms 0.8.1, only the executables | Apache-2.0 | https://crates.io/crates/moxcms/0.8.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | normpath 1.5.2 | Apache-2.0 | https://crates.io/crates/normpath/1.5.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | num-conv 0.2.2 | Apache-2.0 | https://crates.io/crates/num-conv/0.2.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | num-traits 0.2.19, only the executables | Apache-2.0 | https://crates.io/crates/num-traits/0.2.19 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | once_cell 1.21.4 | Apache-2.0 | https://crates.io/crates/once_cell/1.21.4 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | once_cell_polyfill 1.70.2, only the executables | Apache-2.0 | https://crates.io/crates/once_cell_polyfill/1.70.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | oneshot 0.2.1, only the executables | Apache-2.0 | https://crates.io/crates/oneshot/0.2.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `os_info-LICENSE.txt` | os_info 3.15.0, only the executables | MIT | `LICENSE` of https://crates.io/crates/os_info/3.15.0 | `44b62aa8f8a212f36d120a4f719438765020731207fd78bf28768032291df836` |
| `Apache-2.0.txt` | percent-encoding 2.3.2 | Apache-2.0 | https://crates.io/crates/percent-encoding/2.3.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | png 0.18.1, only the executables | Apache-2.0 | https://crates.io/crates/png/0.18.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Unicode-3.0.txt` | potential_utf 0.1.6 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/potential_utf/0.1.6 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Apache-2.0.txt` | powerfmt 0.2.0 | Apache-2.0 | https://crates.io/crates/powerfmt/0.2.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pretty-bytes-rust 0.3.0, only the executables | Apache-2.0 | https://crates.io/crates/pretty-bytes-rust/0.3.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | proc-macro2 1.0.107 | Apache-2.0 | https://crates.io/crates/proc-macro2/1.0.107 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `progress-streams-LICENSE.txt` | progress-streams 1.1.0, only the executables | MIT | `LICENSE` of https://crates.io/crates/progress-streams/1.1.0 | `97c6b886c115baca7675e470f040a3ce2ff6d5cd2fc55a3d44538ed142ca9767` |
| `Apache-2.0.txt` | pxfm 0.1.30, only the executables | Apache-2.0 | https://crates.io/crates/pxfm/0.1.30 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pyo3 0.29.2, only `velopack.pyd` | Apache-2.0 | https://crates.io/crates/pyo3/0.29.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pyo3-ffi 0.29.2, only `velopack.pyd` | Apache-2.0 | https://crates.io/crates/pyo3-ffi/0.29.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pyo3-log 0.13.4, only `velopack.pyd` | Apache-2.0 | https://crates.io/crates/pyo3-log/0.13.4 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pyo3-macros 0.29.2, only `velopack.pyd` | Apache-2.0 | https://crates.io/crates/pyo3-macros/0.29.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pyo3-macros-backend 0.29.2, only `velopack.pyd` | Apache-2.0 | https://crates.io/crates/pyo3-macros-backend/0.29.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | quote 1.0.47 | Apache-2.0 | https://crates.io/crates/quote/1.0.47 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | rand 0.10.3 | Apache-2.0 | https://crates.io/crates/rand/0.10.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | rand_core 0.10.1 | Apache-2.0 | https://crates.io/crates/rand_core/0.10.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | rayon 1.12.0, only the executables | Apache-2.0 | https://crates.io/crates/rayon/1.12.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | rayon-core 1.13.0, only the executables | Apache-2.0 | https://crates.io/crates/rayon-core/1.13.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | regex 1.13.1 | Apache-2.0 | https://crates.io/crates/regex/1.13.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | regex-automata 0.4.18 | Apache-2.0 | https://crates.io/crates/regex-automata/0.4.18 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | regex-syntax 0.8.11 | Apache-2.0 | https://crates.io/crates/regex-syntax/0.8.11 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `regex-syntax-LICENSE-UNICODE.txt` | regex-syntax 0.8.11, Unicode tables | Unicode | `src/unicode_tables/LICENSE-UNICODE` of https://crates.io/crates/regex-syntax/0.8.11 | `74db5baf44a41b1000312c673544b3374e4198af5605c7f9080a402cec42cfa3` |
| `Apache-2.0.txt` | remove_dir_all 1.0.0, only the executables | Apache-2.0 | https://crates.io/crates/remove_dir_all/1.0.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `ring-LICENSE.txt` | ring 0.17.14 | Apache-2.0 AND ISC | `LICENSE` of https://crates.io/crates/ring/0.17.14 | `b3d734001a94efff3579978d953391aa7115f877657d25eb54037a43875d078a` |
| `ring-LICENSE-BoringSSL.txt` | ring 0.17.14, `LICENSE-BoringSSL` | Apache-2.0 | `LICENSE-BoringSSL` of https://crates.io/crates/ring/0.17.14 | `005fc765ddc5115da796cca915baa9557abae13ff35e0a47c47affc56f6c414d` |
| `ring-LICENSE-other-bits.txt` | ring 0.17.14, `LICENSE-other-bits` | ISC | `LICENSE-other-bits` of https://crates.io/crates/ring/0.17.14 | `f025ccfb7dfb6bdfedc75ca0f67acc69e6fb4998143d834f7c2f38a29989680f` |
| `ring-fiat-LICENSE.txt` | ring 0.17.14, `third_party/fiat/LICENSE` | Apache-2.0 | `third_party/fiat/LICENSE` of https://crates.io/crates/ring/0.17.14 | `9eacbcb81be660840c714a560a9d65ba07913db98dd4baf969f78dd499fdd60f` |
| `Apache-2.0.txt` | rustc-hash 2.1.3, only the executables | Apache-2.0 | https://crates.io/crates/rustc-hash/2.1.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | rustls 0.23.45 | Apache-2.0 | https://crates.io/crates/rustls/0.23.45 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | rustls-pki-types 1.15.1 | Apache-2.0 | https://crates.io/crates/rustls-pki-types/1.15.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `rustls-webpki-LICENSE.txt` | rustls-webpki 0.103.15 | ISC | `LICENSE` of https://crates.io/crates/rustls-webpki/0.103.15 | `5b698ca13897be3afdb7174256fa1574f8c6892b8bea1a66dd6469d3fe27885a` |
| `Apache-2.0.txt` | rustversion 1.0.23, only `velopack.pyd` | Apache-2.0 | https://crates.io/crates/rustversion/1.0.23 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `UNLICENSE.txt` | same-file 1.0.6, only the executables | Unlicense | https://crates.io/crates/same-file/1.0.6 | `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c` |
| `Apache-2.0.txt` | self_cell 1.3.0, only the executables | Apache-2.0 | https://crates.io/crates/self_cell/1.3.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | semver 1.0.28 | Apache-2.0 | https://crates.io/crates/semver/1.0.28 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | serde 1.0.229 | Apache-2.0 | https://crates.io/crates/serde/1.0.229 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | serde_core 1.0.229 | Apache-2.0 | https://crates.io/crates/serde_core/1.0.229 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | serde_derive 1.0.229 | Apache-2.0 | https://crates.io/crates/serde_derive/1.0.229 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | serde_json 1.0.151 | Apache-2.0 | https://crates.io/crates/serde_json/1.0.151 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | sha1 0.11.0 | Apache-2.0 | https://crates.io/crates/sha1/0.11.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `sha1_smol-LICENSE.txt` | sha1_smol 1.0.1, only the executables | BSD-3-Clause | `LICENSE` of https://crates.io/crates/sha1_smol/1.0.1 | `282a21b0710441c364025461a447362daf18f5798a7b72ae2f801a2aa536da51` |
| `Apache-2.0.txt` | sha2 0.11.0 | Apache-2.0 | https://crates.io/crates/sha2/0.11.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `simd-adler32-LICENSE.txt` | simd-adler32 0.3.10 | MIT | `LICENSE.md` of https://crates.io/crates/simd-adler32/0.3.10 | `42a35170233e83e18856792e748de4c1ce4a63b2afce9a370c89ef3fe23f9f2d` |
| `simple-stopwatch-LICENSE.txt` | simple-stopwatch 0.1.4, only the executables | MIT | `LICENSE` of https://crates.io/crates/simple-stopwatch/0.1.4 | `dd9634ebc332db7952c72373a535bce6d55c9c398deaab26caa3d0927d9bb41b` |
| `Apache-2.0.txt` | simplelog 0.12.2 | Apache-2.0 | https://crates.io/crates/simplelog/0.12.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | smallvec 1.16.1 | Apache-2.0 | https://crates.io/crates/smallvec/1.16.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | stable_deref_trait 1.2.1 | Apache-2.0 | https://crates.io/crates/stable_deref_trait/1.2.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `strsim-LICENSE.txt` | strsim 0.11.1, only the executables | MIT | `LICENSE` of https://crates.io/crates/strsim/0.11.1 | `1e697ce8d21401fbf1bddd9b5c3fd4c4c79ae1e3bdf51f81761c85e11d5a89cd` |
| `strum-LICENSE.txt` | strum 0.28.0, only the executables | MIT | `LICENSE` of https://crates.io/crates/strum/0.28.0 | `8bce3b45e49ecd1461f223b46de133d8f62cd39f745cfdaf81bee554b908bd42` |
| `strum-LICENSE.txt` | strum_macros 0.28.0, only the executables | MIT | `LICENSE` of https://crates.io/crates/strum_macros/0.28.0 | `8bce3b45e49ecd1461f223b46de133d8f62cd39f745cfdaf81bee554b908bd42` |
| `subtle-LICENSE.txt` | subtle 2.6.1 | BSD-3-Clause | `LICENSE` of https://crates.io/crates/subtle/2.6.1 | `d1fc1bc0d155df60b2e7705b6b2ae02a05c96f948e1cec6e2fb86360b09f346b` |
| `Apache-2.0.txt` | syn 1.0.109 | Apache-2.0 | https://crates.io/crates/syn/1.0.109 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | syn 2.0.119 | Apache-2.0 | https://crates.io/crates/syn/2.0.119 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | syn 3.0.6 | Apache-2.0 | https://crates.io/crates/syn/3.0.6 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `synstructure-LICENSE.txt` | synstructure 0.13.2, only the executables | MIT | `LICENSE` of https://crates.io/crates/synstructure/0.13.2 | `219920e865eee70b7dcfc948a86b099e7f4fe2de01bcca2ca9a20c0a033f2b59` |
| `synstructure-LICENSE.txt` | synstructure 0.14.0 | MIT | `LICENSE` of https://crates.io/crates/synstructure/0.14.0 | `219920e865eee70b7dcfc948a86b099e7f4fe2de01bcca2ca9a20c0a033f2b59` |
| `Apache-2.0.txt` | sys-locale 0.3.2, only the executables | Apache-2.0 | https://crates.io/crates/sys-locale/0.3.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `UNLICENSE.txt` | termcolor 1.4.1 | Unlicense | https://crates.io/crates/termcolor/1.4.1 | `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c` |
| `Apache-2.0.txt` | thiserror 2.0.20 | Apache-2.0 | https://crates.io/crates/thiserror/2.0.20 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | thiserror-impl 2.0.20 | Apache-2.0 | https://crates.io/crates/thiserror-impl/2.0.20 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | time 0.1.45, only the executables | Apache-2.0 | https://crates.io/crates/time/0.1.45 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | time 0.3.55 | Apache-2.0 | https://crates.io/crates/time/0.3.55 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | time-core 0.1.9 | Apache-2.0 | https://crates.io/crates/time-core/0.1.9 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | time-macros 0.2.32 | Apache-2.0 | https://crates.io/crates/time-macros/0.2.32 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Unicode-3.0.txt` | tinystr 0.7.6, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/tinystr/0.7.6 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | tinystr 0.8.4 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/tinystr/0.8.4 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Apache-2.0.txt` | type-map 0.5.1, only the executables | Apache-2.0 | https://crates.io/crates/type-map/0.5.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | typed-path 0.12.3 | Apache-2.0 | https://crates.io/crates/typed-path/0.12.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | typenum 1.20.1 | Apache-2.0 | https://crates.io/crates/typenum/1.20.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | unic-langid 0.9.6, only the executables | Apache-2.0 | https://crates.io/crates/unic-langid/0.9.6 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | unic-langid-impl 0.9.6, only the executables | Apache-2.0 | https://crates.io/crates/unic-langid-impl/0.9.6 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | unicode-ident 1.0.26 | Apache-2.0 | https://crates.io/crates/unicode-ident/1.0.26 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `unicode-ident-LICENSE-UNICODE.txt` | unicode-ident 1.0.26, Unicode tables | Unicode-3.0 | `LICENSE-UNICODE` of https://crates.io/crates/unicode-ident/1.0.26 | `f7db81051789b729fea528a63ec4c938fdcb93d9d61d97dc8cc2e9df6d47f2a1` |
| `untrusted-LICENSE.txt` | untrusted 0.9.0 | ISC | `LICENSE.txt` of https://crates.io/crates/untrusted/0.9.0 | `7abd9b6960dcf7d4d0a48606a5b71bfe37d472db68d70637f3a58a56785f1621` |
| `Apache-2.0.txt` | ureq 3.4.2 | Apache-2.0 | https://crates.io/crates/ureq/3.4.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | ureq-proto 0.6.4 | Apache-2.0 | https://crates.io/crates/ureq-proto/0.6.4 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | url 2.5.8 | Apache-2.0 | https://crates.io/crates/url/2.5.8 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | utf8-zero 0.8.1 | Apache-2.0 | https://crates.io/crates/utf8-zero/0.8.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | utf8_iter 1.0.4 | Apache-2.0 | https://crates.io/crates/utf8_iter/1.0.4 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | utf8parse 0.2.2, only the executables | Apache-2.0 | https://crates.io/crates/utf8parse/0.2.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | uuid 1.26.1 | Apache-2.0 | https://crates.io/crates/uuid/1.26.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | wait-timeout 0.2.1, only the executables | Apache-2.0 | https://crates.io/crates/wait-timeout/0.2.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `UNLICENSE.txt` | walkdir 2.5.0, only the executables | Unlicense | https://crates.io/crates/walkdir/2.5.0 | `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c` |
| `webpki-roots-LICENSE.txt` | webpki-roots 1.0.9 | CDLA-Permissive-2.0 | `LICENSE` of https://crates.io/crates/webpki-roots/1.0.9 | `e271993808fec50ab29350b39539cdec611a9103f827e0aa26d61da70e2d33f8` |
| `webview2-com-sys-LICENSE.txt` | webview2-com-sys 0.39.1, only the executables | MIT | `LICENSE` of https://github.com/wravery/webview2-rs at `edc2caf886175ccaebe86078c9cfe1ae2a187328`, the commit of https://crates.io/crates/webview2-com-sys/0.39.1 | `0dcf41516e608bbcb6cdc5229feb7b86fe4a643b85e7df251133c93408fdac73` |
| `webview2-loader-LICENSE.txt` | WebView2 loader 1.0.3800.47, in webview2-com-sys | BSD-3-Clause | `LICENSE.txt` of https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3800.47 | `0af8f1b807512aae39c2ac1aa4d0cae65cabecb6fd554b8439a5162a0d6eca55` |
| `webview2-loader-NOTICE.txt` | WebView2 loader 1.0.3800.47, in webview2-com-sys | BSD-3-Clause | `NOTICE.txt` of https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3800.47 | `106423785c5b7eba0a8e61d1837f2132e9c828e20ad530f565d981c1df60dd90` |
| `Apache-2.0.txt` | weezl 0.1.12, only the executables | Apache-2.0 | https://crates.io/crates/weezl/0.1.12 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | widestring 1.2.1, only the executables | Apache-2.0 | https://crates.io/crates/widestring/1.2.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | winapi 0.3.9, only the executables | Apache-2.0 | https://crates.io/crates/winapi/0.3.9 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `UNLICENSE.txt` | winapi-util 0.1.11 | Unlicense | https://crates.io/crates/winapi-util/0.1.11 | `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c` |
| `Apache-2.0.txt` | windows 0.62.2 | Apache-2.0 | https://crates.io/crates/windows/0.62.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-collections 0.3.2 | Apache-2.0 | https://crates.io/crates/windows-collections/0.3.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-core 0.62.2 | Apache-2.0 | https://crates.io/crates/windows-core/0.62.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-future 0.3.2 | Apache-2.0 | https://crates.io/crates/windows-future/0.3.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-implement 0.60.2 | Apache-2.0 | https://crates.io/crates/windows-implement/0.60.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-interface 0.59.3 | Apache-2.0 | https://crates.io/crates/windows-interface/0.59.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-link 0.2.1 | Apache-2.0 | https://crates.io/crates/windows-link/0.2.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-numerics 0.3.1 | Apache-2.0 | https://crates.io/crates/windows-numerics/0.3.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-result 0.4.1 | Apache-2.0 | https://crates.io/crates/windows-result/0.4.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-strings 0.5.1 | Apache-2.0 | https://crates.io/crates/windows-strings/0.5.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-sys 0.52.0, only the executables | Apache-2.0 | https://crates.io/crates/windows-sys/0.52.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-sys 0.59.0, only the executables | Apache-2.0 | https://crates.io/crates/windows-sys/0.59.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-sys 0.61.2 | Apache-2.0 | https://crates.io/crates/windows-sys/0.61.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-targets 0.52.6, only the executables | Apache-2.0 | https://crates.io/crates/windows-targets/0.52.6 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows-threading 0.2.1 | Apache-2.0 | https://crates.io/crates/windows-threading/0.2.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | windows_x86_64_msvc 0.52.6, only the executables | Apache-2.0 | https://crates.io/crates/windows_x86_64_msvc/0.52.6 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `winreg-LICENSE.txt` | winreg 0.56.0, only the executables | MIT | `LICENSE` of https://crates.io/crates/winreg/0.56.0 | `ea021d8c6383c84d19c15ce90d3b1602cf448fdcc0bf3772c98e43c7bf1bf1d1` |
| `Unicode-3.0.txt` | writeable 0.5.5, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/writeable/0.5.5 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | writeable 0.6.4 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/writeable/0.6.4 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `xdialog-LICENSE.txt` | xdialog 3.1.9, only the executables | MIT | `LICENSE` of https://crates.io/crates/xdialog/3.1.9 | `8048e478164132a1d7cd70b2d923ffd264fd3ea22c58b172eb41ce76ffe57472` |
| `xml-LICENSE.txt` | xml 1.4.0 | MIT | `LICENSE` of https://crates.io/crates/xml/1.4.0 | `0dc18d924dc0a5f41172a393012843a5eaaef338e795b3645da9cc3b6068220b` |
| `Unicode-3.0.txt` | yoke 0.7.5, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/yoke/0.7.5 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | yoke 0.8.3 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/yoke/0.8.3 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | yoke-derive 0.7.5, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/yoke-derive/0.7.5 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | yoke-derive 0.8.3 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/yoke-derive/0.8.3 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | zerofrom 0.1.8 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/zerofrom/0.1.8 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | zerofrom-derive 0.1.8 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/zerofrom-derive/0.1.8 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Apache-2.0.txt` | zeroize 1.9.0 | Apache-2.0 | https://crates.io/crates/zeroize/1.9.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Unicode-3.0.txt` | zerotrie 0.2.5 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/zerotrie/0.2.5 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | zerovec 0.10.4, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/zerovec/0.10.4 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | zerovec 0.11.8 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/zerovec/0.11.8 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | zerovec-derive 0.10.4, only the executables | Unicode-3.0 | `LICENSE` of https://crates.io/crates/zerovec-derive/0.10.4 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `Unicode-3.0.txt` | zerovec-derive 0.11.6 | Unicode-3.0 | `LICENSE` of https://crates.io/crates/zerovec-derive/0.11.6 | `f367c1b8e1aa262435251e442901da4607b4650e0e63a026f5044473ecfb90f2` |
| `zip-LICENSE.txt` | zip 8.6.0 | MIT | `LICENSE` of https://crates.io/crates/zip/8.6.0 | `58545fed1565e42d687aecec6897d35c6d37ccb71479a137c0deb2203e125c79` |
| `zlib-rs-LICENSE.txt` | zlib-rs 0.6.8 | Zlib | `LICENSE` of https://crates.io/crates/zlib-rs/0.6.8 | `e72111c52b7d96ebe25348dee19f0744f444d3c95ae6b1ecb6ccaecc5bce05ba` |
| `zmij-LICENSE.txt` | zmij 1.0.23 | MIT | `LICENSE-MIT` of https://crates.io/crates/zmij/1.0.23 | `23f18e03dc49df91622fe2a76176497404e46ced8a715d9d2b67a7446571cca3` |
| `Apache-2.0.txt` | zopfli 0.8.3 | Apache-2.0 | https://crates.io/crates/zopfli/0.8.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `zstd-LICENSE.txt` | zstd 0.14.0, only the executables | BSD-3-Clause | `LICENSE` of https://crates.io/crates/zstd/0.14.0 | `ce4868c8e4ebe47a7d4b3c93dbf6b802033e5ae2fa7638098173f80836daac60` |
| `zstd-LICENSE.txt` | zstd-safe 8.0.0, only the executables | BSD-3-Clause | `LICENSE` of https://crates.io/crates/zstd-safe/8.0.0 | `ce4868c8e4ebe47a7d4b3c93dbf6b802033e5ae2fa7638098173f80836daac60` |
| `zstd-LICENSE.txt` | zstd-sys 2.1.0+zstd.1.5.7, only the executables | BSD-3-Clause | `LICENSE` of https://crates.io/crates/zstd-sys/2.1.0+zstd.1.5.7 | `ce4868c8e4ebe47a7d4b3c93dbf6b802033e5ae2fa7638098173f80836daac60` |
| `zstd-1.5.7-LICENSE.txt` | zstd 1.5.7, in zstd-sys | BSD-3-Clause | `zstd/LICENSE` of https://crates.io/crates/zstd-sys/2.1.0+zstd.1.5.7 | `7055266497633c9025b777c78eb7235af13922117480ed5c674677adc381c9d8` |
| `Apache-2.0.txt` | zune-core 0.5.3, only the executables | Apache-2.0 | https://crates.io/crates/zune-core/0.5.3 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | zune-jpeg 0.5.15, only the executables | Apache-2.0 | https://crates.io/crates/zune-jpeg/0.5.15 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | Rust standard library 1.98.1 of `velopack.pyd` | Apache-2.0 | https://github.com/rust-lang/rust | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `rust-Unicode-3.0.txt` | Rust standard library 1.98.1 of `velopack.pyd`, Unicode tables | Unicode-3.0 | `LICENSES/Unicode-3.0.txt` of https://github.com/rust-lang/rust at tag `1.98.1` | `f5062c9a188d81dfe66b56db4182dcf9e4b17c0d9b0d311a8e20b3a1b075c443` |
| `compiler_builtins-LICENSE.txt` | compiler_builtins 0.1.160, in the Rust standard library 1.98.1 of `velopack.pyd` | MIT AND Apache-2.0 WITH LLVM-exception | `library/compiler-builtins/LICENSE.txt` of https://github.com/rust-lang/rust at tag `1.98.1` | `ab6eec6caf0fa5775e411c7a8bc6a45c4ef2956b0980b157ab74fc5cd62a928b` |
| `Apache-2.0.txt` | cfg-if 1.0.4, in the Rust standard library 1.98.1 of `velopack.pyd` | Apache-2.0 | https://crates.io/crates/cfg-if/1.0.4 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | hashbrown 0.17.1, in the Rust standard library 1.98.1 of `velopack.pyd` | Apache-2.0 | https://crates.io/crates/hashbrown/0.17.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | rustc-demangle 0.1.27, in the Rust standard library 1.98.1 of `velopack.pyd` | Apache-2.0 | https://crates.io/crates/rustc-demangle/0.1.27 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | Rust standard library (nightly) of the executables | Apache-2.0 | https://github.com/rust-lang/rust | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `rust-Unicode-3.0.txt` | Rust standard library (nightly) of the executables, Unicode tables | Unicode-3.0 | `LICENSES/Unicode-3.0.txt` of https://github.com/rust-lang/rust at tag `1.100.1` | `f5062c9a188d81dfe66b56db4182dcf9e4b17c0d9b0d311a8e20b3a1b075c443` |
| `compiler_builtins-LICENSE.txt` | compiler_builtins 0.1.160, in the Rust standard library (nightly) of the executables | MIT AND Apache-2.0 WITH LLVM-exception | `library/compiler-builtins/LICENSE.txt` of https://github.com/rust-lang/rust at tag `1.100.1` | `ab6eec6caf0fa5775e411c7a8bc6a45c4ef2956b0980b157ab74fc5cd62a928b` |
| `Apache-2.0.txt` | cfg-if 1.0.4, in the Rust standard library (nightly) of the executables | Apache-2.0 | https://crates.io/crates/cfg-if/1.0.4 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | hashbrown 0.17.1, in the Rust standard library (nightly) of the executables | Apache-2.0 | https://crates.io/crates/hashbrown/0.17.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | rustc-demangle 0.1.28, in the Rust standard library (nightly) of the executables | Apache-2.0 | https://crates.io/crates/rustc-demangle/0.1.28 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
