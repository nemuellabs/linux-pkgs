# linux-pkgs

An automated, GPG-signed package repository for Linux applications (`.deb` & `.rpm`) whose releases are published on **GitHub Releases**, hosted at [linux-pkgs.nemuellabs.com](https://linux-pkgs.nemuellabs.com).

Instead of hosting heavy binary archives directly on static storage, `linux-pkgs` tracks upstream GitHub Releases every 12 hours, generates and GPG-signs repository metadata, obtains SHA-256 digests, and uses edge HTTP redirects so package managers download `.deb` and `.rpm` assets straight from GitHub Releases while enforcing signature and checksum checks.

## Quick setup

Fetch and run the setup script to automatically detect your package manager (`apt`, `dnf`, `yum`, `microdnf`, or `zypper`), import the GPG signing key, configure the repository, and refresh metadata:

```sh
curl -fsSL https://linux-pkgs.nemuellabs.com/setup.sh | sudo sh
```

Once configured, you can install packages as usual using your available package manager.

## Contributing

Contributions are welcome. Feel free to open an issue or create a pull request.

## License

This project is licensed under the [MIT license](LICENSE).
