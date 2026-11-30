{
  description = "dev shell for the tools this repo's pins and check rows name";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/7fd4004d0511991fff3a0524856a9be09e28c5f0";

  outputs = { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; };
      # The kit's conformance suite for /mcp, unchanged, at one kit release. The kit
      # ships no binary and publishes crates only to a private registry, so it is
      # built from the tag; the hash pins the tree the tag named.
      mcp-conformance = pkgs.rustPlatform.buildRustPackage rec {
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
      packages.${system} = { inherit mcp-conformance; };

      devShells.${system}.default = pkgs.mkShell {
        packages = [
          pkgs.python312
          pkgs.uv
        ];
        UV_PYTHON_DOWNLOADS = "never";
      };
    };
}
