# Licence texts of the libraries in the Python interpreter

Read from: `LINUX_PYTHON_SHA256=482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad`
Read from: `WINDOWS_PYTHON_SHA256=51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da`

Both packages contain CPython 3.12.16 of python-build-standalone 20261215. The texts are all files of
`python/licenses` in
https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-x86_64-unknown-linux-gnu-pgo%2Blto-full.tar.zst
(SHA-256 `eff872bb6a82e410bc3299ebde0ab017db93baace8635215644c27ed1a9c5cdf`).
The archive `x86_64-pc-windows-msvc-pgo-full` has the same texts with other line ends.

The list covers the whole interpreter build, so it also names libraries of modules that the packages do not
contain, such as Tcl/Tk and Berkeley DB. The versions are those of `pythonbuild/downloads.json` at tag
`20261215`. `LICENSE.cpython.txt` has the "Licenses and Acknowledgements for Incorporated Software", which
`python/LICENSE.txt` lacks.

| Local file | Component | Licence | Source | SHA256 |
| --- | --- | --- | --- | --- |
| `LICENSE.bdb.txt` | bdb 6.0.19 | Sleepycat | `python/licenses/LICENSE.bdb.txt` | `3bdff06e69991c94664f2ef5c5f8096f60b7dbec071756ea6cc26b445e06ec5b` |
| `LICENSE.bzip2.txt` | bzip2 1.0.8 | bzip2-1.0.6 | `python/licenses/LICENSE.bzip2.txt` | `1f38bbc7caacafd65169276d759c0d88c991b753b643ce35d0e45ea1971dd441` |
| `LICENSE.cpython.txt` | cpython 3.12.16 | Python-2.0 AND CNRI-Python | `python/licenses/LICENSE.cpython.txt` | `86e61415828a8b5b06ec8d024e6f086ce155a8b85fd0c419c0ba4dc004e74fdd` |
| `LICENSE.expat.txt` | expat 2.11.0 | MIT | `python/licenses/LICENSE.expat.txt` | `122f2c27000472a201d337b9b31f7eb2b52d091b02857061a8880371612d9534` |
| `LICENSE.fontconfig.txt` | fontconfig 2.17.1 | MIT | `python/licenses/LICENSE.fontconfig.txt` | `51a51aa9823704fd90bccc616cdd17ebabb5b2b3e9cbde886ca02c7002288067` |
| `LICENSE.freetype.txt` | freetype 2.14.1 | FTL | `python/licenses/LICENSE.freetype.txt` | `5a5ee54c5001bbad1cdc1a57cc3dd4c42199b2da09d39c7ee41fab002d02967f` |
| `LICENSE.libX11.txt` | libX11 1.8.14 | MIT AND X11 | `python/licenses/LICENSE.libX11.txt` | `2daec087a88e7c9b8082557cdeebad5bbb8155a4137472f0b22e269cd99d0c1e` |
| `LICENSE.libXau.txt` | libXau 1.0.12 | MIT | `python/licenses/LICENSE.libXau.txt` | `56abe29bb1d9806a9e04fa9f80fed2c0f18027594df3f098148d814aef6bddfa` |
| `LICENSE.libXft.txt` | libXft 2.3.9 | MIT | `python/licenses/LICENSE.libXft.txt` | `7cda22286b1379b9b73df695f72cbad36595e65b039a5fbc5c89b69ecc44438c` |
| `LICENSE.libXrender.txt` | libXrender 0.9.12 | MIT | `python/licenses/LICENSE.libXrender.txt` | `bbe1db89c48816c48248796adac91defd8fbde1141b145f01511781ab87f29a1` |
| `LICENSE.libedit.txt` | libedit 20260512-3.1 | BSD-3-Clause | `python/licenses/LICENSE.libedit.txt` | `29cea33c32bbc9785142386377915612a2fa786482c46843383384aded2e09b1` |
| `LICENSE.libffi.txt` | libffi 3.8.3 | MIT | `python/licenses/LICENSE.libffi.txt` | `deaf3a42effb551a5b140fa9afefed183a27f1341c6d1bf430d106a5e6931fc0` |
| `LICENSE.liblzma.txt` | xz 5.8.5 | 0BSD | `python/licenses/LICENSE.liblzma.txt` | `9a4062de0a2c388a98cf35a35d348b62fa97c838a71c3c28ee1a2d7d0a565b02` |
| `LICENSE.libuuid.txt` | uuid 1.0.3 | BSD-3-Clause | `python/licenses/LICENSE.libuuid.txt` | `122ee1f7e258f2c3c0e538a75c037684f420454bf3850ddc74ce750bbf5fe86b` |
| `LICENSE.libxcb.txt` | libxcb 1.17.0 | MIT | `python/licenses/LICENSE.libxcb.txt` | `c5ffbfeaa501071ceeb97b7de2c0d703fdaa35de01c0fb6cbac1c28453a3e9fd` |
| `LICENSE.mpdecimal.txt` | mpdecimal 4.0.0 | BSD-2-Clause | `python/licenses/LICENSE.mpdecimal.txt` | `669512af7219f58be03a398766d7c9da11a3b3df9d3f05cb74c5ceca25c8da3b` |
| `LICENSE.ncurses.txt` | ncurses 6.5 | X11 | `python/licenses/LICENSE.ncurses.txt` | `87a4c4442337b8968ef956031c406b74f9cb7149b7ba87311bdaba534816201c` |
| `LICENSE.openssl-3.txt` | openssl 3.5.10 | Apache-2.0 | `python/licenses/LICENSE.openssl-3.txt` | `7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a` |
| `LICENSE-sqlite.txt` | SQLite 3.55.0 | public domain | `python/licenses/LICENSE.sqlite.txt` | `38bef3d28b24f145ea293bd3b6eb4b20396982abc8303128fb493986ea5bc719` |
| `LICENSE.tcl.txt` | tcl 9.0.5, tk 9.0.5, tk-windows-bin-904 9.0.4, tk-windows-bin-8615 8.6.15 | TCL | `python/licenses/LICENSE.tcl.txt` | `c0a69a2bfd757361ec7e6143973b103c90409316b49e9c88db26ad6388e79f16` |
| `LICENSE.tix.txt` | tix 8.4.3.6 | TCL | `python/licenses/LICENSE.tix.txt` | `3ac5cdd0bef6c43ce34c6a7ced452081d9e5a0bf94082b9f9147d23ec9e214f5` |
| `LICENSE.zlib-ng.txt` | zlib-ng 2.2.4 | Zlib | `python/licenses/LICENSE.zlib-ng.txt` | `6c9f0d975b41afaa34d22f55bb8986ce69e5cb7ad327cb2b28820cd425edf5ee` |
| `LICENSE.zlib.txt` | zlib 1.4 | Zlib | `python/licenses/LICENSE.zlib.txt` | `e32ff4e00d9d94930537635291da39e7e612703334bf6fde8c7f1686fe8a45a2` |
| `LICENSE.zstd.txt` | zstd 1.6.0 | BSD-3-Clause | `python/licenses/LICENSE.zstd.txt` | `7055266497633c9025b777c78eb7235af13922117480ed5c674677adc381c9d8` |
