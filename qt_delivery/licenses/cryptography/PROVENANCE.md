# Licence texts of the libraries in cryptography

Read from: `cryptography==51.0.1`

`_rust.abi3.so` of the Linux wheel contains OpenSSL and Rust crates. The components are all entries of the
two files in `cryptography-51.0.1.dist-info/sboms`, build tools included, and the Rust standard library of
the compiler that the file names, 1.100.1, with the dependencies of `library/Cargo.lock` for Linux
(`cargo tree --locked -e normal -p std --features backtrace,panic-unwind`).

`Apache-2.0.txt` is `LICENSE-APACHE` of https://crates.io/crates/base64/0.23.1. It serves every crate
that offers Apache-2.0; none of them has a NOTICE file.

| Local file | Component | Licence | Source | SHA256 |
| --- | --- | --- | --- | --- |
| `openssl-LICENSE.txt` | OpenSSL 4.1.1 | Apache-2.0 | `LICENSE.txt` of https://github.com/openssl/openssl/releases/download/openssl-4.1.1/openssl-4.1.1.tar.gz | `7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a` |
| `asn1-LICENSE.txt` | asn1 0.25.1 | BSD-3-Clause | `LICENSE` of https://crates.io/crates/asn1/0.25.1 | `c6deb2d156619439e147f8b62e1b3928598c8e3652ec8b56cc039490696b3985` |
| `asn1-LICENSE.txt` | asn1_derive 0.25.1 | BSD-3-Clause | `LICENSE` of https://crates.io/crates/asn1_derive/0.25.1 | `c6deb2d156619439e147f8b62e1b3928598c8e3652ec8b56cc039490696b3985` |
| `Apache-2.0.txt` | base64 0.23.1 | Apache-2.0 | https://crates.io/crates/base64/0.23.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | bitflags 2.13.2 | Apache-2.0 | https://crates.io/crates/bitflags/2.13.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cc 1.12.0 | Apache-2.0 | https://crates.io/crates/cc/1.12.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cfg-if 1.0.5 | Apache-2.0 | https://crates.io/crates/cfg-if/1.0.5 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cryptography-cffi 0.51.1 | Apache-2.0 | https://github.com/pyca/cryptography at tag `51.0.1` | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cryptography-crypto 0.51.1 | Apache-2.0 | https://github.com/pyca/cryptography at tag `51.0.1` | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cryptography-keepalive 0.51.1 | Apache-2.0 | https://github.com/pyca/cryptography at tag `51.0.1` | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cryptography-key-parsing 0.51.1 | Apache-2.0 | https://github.com/pyca/cryptography at tag `51.0.1` | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cryptography-openssl 0.51.1 | Apache-2.0 | https://github.com/pyca/cryptography at tag `51.0.1` | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cryptography-x509 0.51.1 | Apache-2.0 | https://github.com/pyca/cryptography at tag `51.0.1` | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cryptography-x509-verification 0.51.1 | Apache-2.0 | https://github.com/pyca/cryptography at tag `51.0.1` | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | find-msvc-tools 0.1.16 | Apache-2.0 | https://crates.io/crates/find-msvc-tools/0.1.16 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | foreign-types 0.3.2 | Apache-2.0 | https://crates.io/crates/foreign-types/0.3.2 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | foreign-types-shared 0.1.1 | Apache-2.0 | https://crates.io/crates/foreign-types-shared/0.1.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | heck 0.5.0 | Apache-2.0 | https://crates.io/crates/heck/0.5.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | itoa 1.0.19 | Apache-2.0 | https://crates.io/crates/itoa/1.0.19 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | libc 0.2.191 | Apache-2.0 | https://crates.io/crates/libc/0.2.191 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | once_cell 1.21.4 | Apache-2.0 | https://crates.io/crates/once_cell/1.21.4 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | openssl 0.10.82 | Apache-2.0 | https://crates.io/crates/openssl/0.10.82 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | openssl-macros 0.1.1 | Apache-2.0 | https://crates.io/crates/openssl-macros/0.1.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `openssl-sys-LICENSE.txt` | openssl-sys 0.9.118 | MIT | `LICENSE-MIT` of https://crates.io/crates/openssl-sys/0.9.118 | `378f5840b258e2779c39418f3f2d7b2ba96f1c7917dd6be0713f88305dbda397` |
| `pem-LICENSE.txt` | pem 4.0.0 | MIT | `LICENSE.md` of https://crates.io/crates/pem/4.0.0 | `b7c76ff4466a3aeb6a7d903e81b651335e97d64ecb857e2ee9812a36c6fd1acf` |
| `Apache-2.0.txt` | pkg-config 0.3.34 | Apache-2.0 | https://crates.io/crates/pkg-config/0.3.34 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | portable-atomic 1.15.0 | Apache-2.0 | https://crates.io/crates/portable-atomic/1.15.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | proc-macro2 1.0.107 | Apache-2.0 | https://crates.io/crates/proc-macro2/1.0.107 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pyo3 0.30.1 | Apache-2.0 | https://crates.io/crates/pyo3/0.30.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pyo3-build-config 0.30.1 | Apache-2.0 | https://crates.io/crates/pyo3-build-config/0.30.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pyo3-ffi 0.30.1 | Apache-2.0 | https://crates.io/crates/pyo3-ffi/0.30.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pyo3-macros 0.30.1 | Apache-2.0 | https://crates.io/crates/pyo3-macros/0.30.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | pyo3-macros-backend 0.30.1 | Apache-2.0 | https://crates.io/crates/pyo3-macros-backend/0.30.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | quote 1.0.47 | Apache-2.0 | https://crates.io/crates/quote/1.0.47 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | self_cell 1.3.0 | Apache-2.0 | https://crates.io/crates/self_cell/1.3.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | shlex 2.0.1 | Apache-2.0 | https://crates.io/crates/shlex/2.0.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | syn 2.0.119 | Apache-2.0 | https://crates.io/crates/syn/2.0.119 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | syn 3.0.10 | Apache-2.0 | https://crates.io/crates/syn/3.0.10 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `target-lexicon-LICENSE.txt` | target-lexicon 0.13.6 | Apache-2.0 WITH LLVM-exception | `LICENSE` of https://crates.io/crates/target-lexicon/0.13.6 | `268872b9816f90fd8e85db5a28d33f8150ebb8dd016653fb39ef1f94f2686bc5` |
| `Apache-2.0.txt` | unicode-ident 1.0.27 | Apache-2.0 | https://crates.io/crates/unicode-ident/1.0.27 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `unicode-ident-LICENSE-UNICODE.txt` | unicode-ident 1.0.27, Unicode tables | Unicode-3.0 | `LICENSE-UNICODE` of https://crates.io/crates/unicode-ident/1.0.27 | `f7db81051789b729fea528a63ec4c938fdcb93d9d61d97dc8cc2e9df6d47f2a1` |
| `Apache-2.0.txt` | vcpkg 0.2.15 | Apache-2.0 | https://crates.io/crates/vcpkg/0.2.15 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | Rust standard library 1.100.1 | Apache-2.0 | https://github.com/rust-lang/rust | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `rust-Unicode-3.0.txt` | Rust standard library 1.100.1, Unicode tables | Unicode-3.0 | `LICENSES/Unicode-3.0.txt` of https://github.com/rust-lang/rust at tag `1.100.1` | `f5062c9a188d81dfe66b56db4182dcf9e4b17c0d9b0d311a8e20b3a1b075c443` |
| `compiler_builtins-LICENSE.txt` | compiler_builtins 0.1.160, in the Rust standard library 1.100.1 | MIT AND Apache-2.0 WITH LLVM-exception | `library/compiler-builtins/LICENSE.txt` of https://github.com/rust-lang/rust at tag `1.100.1` | `ab6eec6caf0fa5775e411c7a8bc6a45c4ef2956b0980b157ab74fc5cd62a928b` |
| `Apache-2.0.txt` | addr2line 0.27.1, in the Rust standard library 1.100.1 | Apache-2.0 | https://crates.io/crates/addr2line/0.27.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | adler2 2.0.1, in the Rust standard library 1.100.1 | Apache-2.0 | https://crates.io/crates/adler2/2.0.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | cfg-if 1.0.4, in the Rust standard library 1.100.1 | Apache-2.0 | https://crates.io/crates/cfg-if/1.0.4 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | gimli 0.34.0, in the Rust standard library 1.100.1 | Apache-2.0 | https://crates.io/crates/gimli/0.34.0 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | hashbrown 0.17.1, in the Rust standard library 1.100.1 | Apache-2.0 | https://crates.io/crates/hashbrown/0.17.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | libc 0.2.189, in the Rust standard library 1.100.1 | Apache-2.0 | https://crates.io/crates/libc/0.2.189 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `UNLICENSE.txt` | memchr 2.8.3, in the Rust standard library 1.100.1 | Unlicense | https://crates.io/crates/memchr/2.8.3 | `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c` |
| `Apache-2.0.txt` | miniz_oxide 0.9.1, in the Rust standard library 1.100.1 | Apache-2.0 | https://crates.io/crates/miniz_oxide/0.9.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | object 0.39.1, in the Rust standard library 1.100.1 | Apache-2.0 | https://crates.io/crates/object/0.39.1 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `Apache-2.0.txt` | rustc-demangle 0.1.28, in the Rust standard library 1.100.1 | Apache-2.0 | https://crates.io/crates/rustc-demangle/0.1.28 | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
