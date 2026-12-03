# Contributing to pytest-impacted

Thank you for your interest in contributing to pytest-impacted! We welcome contributions from the community and appreciate your help in making this project better.

## Getting Started

### Prerequisites

- Python 3.11 or higher
- Git 2.24 or newer
- A GitHub account
- Optionally, a Rust toolchain, to build the Rust extension (on macOS 27 and later, Rust 1.98 or newer: macOS
  refuses to load the extension an older one builds)

### Setting Up Your Development Environment

1. Fork the repository on GitHub
2. Clone your fork locally:
   ```bash
   git clone https://github.com/YOUR_USERNAME/pytest-impacted.git
   cd pytest-impacted
   ```
3. Install the package, its development tools and the optional Rust extension into `.venv` (the extension builds
   from source, so a Rust toolchain is needed; leave out `--all-extras` without one):
   ```bash
   uv sync --all-extras --dev
   ```
4. Install the git hooks, which run the linters and the tests your change impacts on each commit:
   ```bash
   uv run pre-commit install
   ```

## How to Contribute

### Reporting Bugs

If you find a bug, please create an issue using our **Bug Report** template. This helps us understand and reproduce the issue quickly. Include:

- A clear description of the problem
- Steps to reproduce the issue
- Expected vs actual behavior
- Your environment details (Python version, pytest version, etc.)
- Any relevant code snippets or error messages

### Suggesting Features

We welcome feature suggestions! Please use our **Feature Request** template when creating an issue. Help us understand:

- The problem your feature would solve
- How you envision the feature working
- Any alternatives you've considered
- Whether you're willing to help implement it

### Contributing Code

1. **Create a branch** for your work:
   ```bash
   git checkout -b feature/your-feature-name
   ```

2. **Make your changes** following our coding standards:
   - Write clear, readable code
   - Follow PEP 8 style guidelines
   - Add docstrings to new functions and classes
   - Keep commits focused and atomic

3. **Add tests** for your changes:
   - All new functionality should include tests
   - Ensure existing tests still pass
   - Aim for good test coverage

4. **Run the test suite** (every test, on every core, as CI does):
   ```bash
   uv run python -m pytest -n auto
   ```
   and everything CI enforces: `uv run pre-commit run --all-files`.

5. **Commit your changes**:
   ```bash
   git add .
   git commit -m "Clear description of your changes"
   ```

6. **Push to your fork**:
   ```bash
   git push origin feature/your-feature-name
   ```

7. **Create a Pull Request** on GitHub with:
   - A clear title and description
   - Reference to any related issues
   - Description of what you changed and why

   The CI runs on a pull request from outside the project start once a maintainer approves them, so its checks
   show as waiting until then.

### Code Style

- Follow PEP 8 Python style guidelines. We use `ruff` for linting and formatting.
- Use meaningful variable and function names
- Write clear commit messages
- Keep line length reasonable (ideally under 120 characters)
- Use type hints where appropriate

### Testing

- Write tests for all new functionality
- Ensure all tests pass before submitting a PR
- Include both positive and negative test cases
- Test edge cases and error conditions

## Development Workflow

1. Check existing issues and PRs to avoid duplicate work
2. For significant changes, consider opening an issue first to discuss the approach
3. Create a focused branch for each feature or bug fix
4. Write clear, descriptive commit messages
5. Keep PRs reasonably sized and focused
6. Be responsive to feedback during code review

## Getting Help

- Check existing issues and documentation first
- Create a new issue if you need help or have questions
- Be patient and respectful in all interactions

## Code of Conduct

Please be respectful and constructive in all interactions. We're all here to learn and improve the project together.

See our CODE_OF_CONDUCT.md file in this repository for further details.

## License

By contributing to pytest-impacted, you agree that your contributions will be licensed under the same license as the project.

See our LICENSE file in this repository for further details.

---

Thank you for contributing to pytest-impacted! 🎉
