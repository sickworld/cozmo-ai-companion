# Contributing

Bug fixes, documentation, and new features are welcome. See the [README](README.md) for setup and usage and the [architecture guide](docs/ARCHITECTURE.md) for data flow and safety boundaries. The existing `AGENTS.md` records the initial, empty state of the repository; this file and the README describe the current project.

## Development setup

- Application code is in `cosmobot/`; hardware-free `unittest` cases are in `tests/`.
- The dialogue uses `.venv`; the older SDK uses `.sdk-venv`. Follow the README to install both.
- Run `.venv/bin/python -m unittest discover -s tests -v`. No robot or API key is required.
- Use four spaces for indentation, descriptive `snake_case` names, and focused functions. No formatter or linter is currently mandated.

## Testing changes

Use fakes to test parsing, state transitions, error handling, and privacy without a robot or API key. Changes to motors, face recognition, camera, or audio also benefit from supervised hardware testing. State exactly what was tested: a mock does not prove a physical robot action works.

Motor actions must clean up on stop, failure, and timeout and must not restart after cancellation. Test on a clear, level surface with a person present. SDK and app versions can affect behavior.

## Pull requests

Describe the problem, resulting behavior, checks performed, and important limitations. Link relevant issues; include a screenshot or short video when it helps review a visible change. Use short, descriptive commit subjects. The project has no established commit-history convention.

Never commit API keys, real audio recordings, camera images, device identifiers, personal notes, or face data. Use fictional test data. The MIT license for this project does not change the separate terms of the SDK, app, Vosk, or its models.
