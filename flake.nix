{
  description = "dev shell for the tools this repo's pins and check rows name";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-darwin" ];
      each = f: nixpkgs.lib.genAttrs systems (system: f (import nixpkgs { inherit system; }));
      # The kit's conformance suite for /mcp, unchanged, at one kit release. The kit
      # ships no binary and publishes crates only to a private registry, so it is
      # built from the tag; the hash pins the tree the tag named.
      mcp-conformance = pkgs: pkgs.rustPlatform.buildRustPackage rec {
        pname = "mcp-conformance";
        version = "0.1.9";
        src = pkgs.fetchFromGitHub {
          owner = "DeckDumpster";
          repo = "dumpster-kit";
          tag = "v${version}";
          hash = "sha256-jkp4KlGNBOWl7+Ye61/Hn0TTIlkz5Q2tjKmVhRZadd0=";
        };
        cargoLock.lockFile = "${src}/Cargo.lock";
        cargoBuildFlags = [ "-p" "dumpster-kit-mcp" "--bin" "mcp-conformance" ];
        doCheck = false;
        meta.mainProgram = "mcp-conformance";
      };
      # The program the site runs for friends' cards (db/friends_copy.py), which the
      # unit tier runs; Containerfile.deps and Containerfile.test build the same tag.
      materializer = pkgs: pkgs.rustPlatform.buildRustPackage rec {
        pname = "dumpster-kit-materializer";
        version = "0.2.0";
        src = pkgs.fetchFromGitHub {
          owner = "DeckDumpster";
          repo = "dumpster-kit";
          tag = "v${version}";
          hash = "sha256-EVCoBELwYD7saGBl8JNWPMMWsDpOZb5pHuYvmxdjQLI=";
        };
        cargoLock.lockFile = "${src}/Cargo.lock";
        cargoBuildFlags = [ "-p" "dumpster-kit-materializer" ];
        # nixpkgs' cargo hook asks for the system SQLite; the container builds use the
        # bundled one, and the tests must run the SQLite the site runs.
        preBuild = "unset LIBSQLITE3_SYS_USE_PKG_CONFIG";
        doCheck = false;
        meta.mainProgram = "dumpster-kit-materializer";
      };
    in {
      packages = each (pkgs: {
        mcp-conformance = mcp-conformance pkgs;
        materializer = materializer pkgs;
      });

      devShells = each (pkgs: {
        default = pkgs.mkShell {
          packages = [
            pkgs.python312
            pkgs.uv
          ];
          UV_PYTHON_DOWNLOADS = "never";
        };
      });
    };
}
