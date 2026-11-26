{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-24.05";
    tools.url = "git+http://{HOST}/{ORG}/go-tools";
  };
  outputs = { self, nixpkgs, tools }: { };
}
