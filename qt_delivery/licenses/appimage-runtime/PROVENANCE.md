# AppImage runtime licence texts

Read from: `APPIMAGE_RUNTIME_SHA256=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d`

The AppImage starts with the runtime `runtime-x86_64` of type2-runtime 20251108,
https://github.com/AppImage/type2-runtime/releases/tag/20251108. The components are
`src/runtime/runtime.c` and the libraries it links statically (`src/runtime/Makefile`).
Another runtime needs its components and versions read again.

| Local file | Component | Licence | Source | SHA256 |
| --- | --- | --- | --- | --- |
| `type2-runtime-LICENSE.txt` | type2-runtime 20251108 | MIT | https://github.com/AppImage/type2-runtime/blob/20251108/LICENSE | `aa154fc9070614bbe7921f89db11efd1dba7a1f3a41685958110e2230f9c0ca1` |
| `type2-runtime-header.txt` | type2-runtime 20251108 | MIT | first comment of https://github.com/AppImage/type2-runtime/blob/20251108/src/runtime/runtime.c | `3e8f28e61617bcddf9eb96e635b48a893892481ed839c5035235ae0afc5685a1` |
| `musl-COPYRIGHT.txt` | musl 1.2.5 | MIT | `COPYRIGHT` in https://distfiles.alpinelinux.org/distfiles/v3.21/musl-1.2.5.tar.gz | `f9bc4423732350eb0b3f7ed7e91d530298476f8fec0c6c427a1c04ade22655af` |
| `libfuse-LICENSE.txt` | libfuse 3.15.0, patched | LGPL-2.1 | https://github.com/libfuse/libfuse/blob/fuse-3.15.0/LICENSE | `b8832d9caaa075bbbd2aef24efa09f8b7ab66a832812d88c602da0c7b4397fad` |
| `libfuse-LGPL2.txt` | libfuse 3.15.0, patched | LGPL-2.1 | https://github.com/libfuse/libfuse/blob/fuse-3.15.0/LGPL2.txt | `dc626520dcd53a22f727af3ee42c770e56c97a64fe3adb063799d8ab032fe551` |
| `squashfuse-LICENSE.txt` | squashfuse 0.5.2 | BSD-2-Clause | https://github.com/vasi/squashfuse/blob/0.5.2/LICENSE | `9e909cc8a8ba27b1a649c964cf9eda37de911f3138c2b64e6d2f01703904ac13` |
| `zstd-LICENSE.txt` | zstd 1.5.6 | BSD-3-Clause | https://github.com/facebook/zstd/blob/v1.5.6/LICENSE | `7055266497633c9025b777c78eb7235af13922117480ed5c674677adc381c9d8` |
| `zlib-LICENSE.txt` | zlib 1.3.1 | Zlib | https://github.com/madler/zlib/blob/v1.3.1/LICENSE | `845efc77857d485d91fb3e0b884aaa929368c717ae8186b66fe1ed2495753243` |
| `mimalloc-LICENSE.txt` | mimalloc 2.1.7 | MIT | https://github.com/microsoft/mimalloc/blob/v2.1.7/LICENSE | `19c99805e7a44a34b297a75d1edea9985e300066dfc024d5c99d4236d4573b5d` |

libfuse is LGPL-2.1 and linked statically. The source of the runtime with its patch
`patches/libfuse/mount.c.diff` and its build scripts, of libfuse and of the other libraries is in
`UtilityTracker-appimage-runtime-sources.tar.gz` on the release page of the same version,
https://github.com/f0ska/utility-tracker/releases. With it the runtime can be built again with a changed libfuse.
