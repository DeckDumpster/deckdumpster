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
    in {
      packages = each (pkgs: { mcp-conformance = mcp-conformance pkgs; });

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
