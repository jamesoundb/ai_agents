# build-verify

The second pass after compass: in the cloned workspace, it resolves what an application's build
really fetches (Go, npm, Python, Maven / Gradle / sbt, Cargo, Bundler, Composer, .NET, CMake /
Conan / vcpkg, SwiftPM, Pub, Mix, submodules, Dockerfiles, Helm and Kustomize) and
compares it with compass's closure. It reports the repositories compass missed, the ones it lists
needlessly, and runtime dependencies found through code-graph. It never runs a repository's own
build scripts. The agent instructions are in [SKILL.md](SKILL.md).

For developers: [Dungeon map and compass: developer guide](../../docs/dungeon-map-compass.md)
(section "Verify a cloned environment").
