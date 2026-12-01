# Repository Guidelines

## Project Structure & Module Organization

This repository is currently empty apart from this guide. As the project grows, keep application code, tests, and static assets in clearly named directories. Group related functionality together and document the resulting layout in the README. Avoid committing generated build output or local dependencies.

## Build, Test, and Development Commands

No build system, runtime, or test runner has been configured yet. When introducing one, document the exact setup, local run, build, and test commands in the README. Prefer repeatable commands that work from the repository root, and pin dependencies using the chosen ecosystem's lockfile where appropriate.

## Coding Style & Naming Conventions

Follow the conventions of the language and frameworks adopted by the project. Use consistent indentation and descriptive names; keep files and functions focused on one responsibility. Add a formatter or linter when the first implementation is introduced, and document how to run it. Follow existing patterns when editing established code.

## Testing Guidelines

Add automated tests for new behavior and regression tests for fixes when a test framework is available. Place tests near the code they exercise or in a dedicated test directory, using the chosen framework's naming conventions. Cover meaningful behavior and edge cases; document the test command and any coverage target once established.

## Commit & Pull Request Guidelines

There is no Git history here from which to infer a commit convention. Use short, imperative commit subjects that describe the change, such as `Add configuration loader`. Keep commits focused. Pull requests should explain the purpose and behavior of the change, list checks performed, and link related issues when available. Include screenshots for visible interface changes.

## Security & Configuration

Keep credentials and machine-specific settings out of version control. Document required configuration variables and provide a safe example configuration without real secrets. Review new dependencies and ignore generated or sensitive local files.
