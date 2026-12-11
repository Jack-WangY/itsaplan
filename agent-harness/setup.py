from setuptools import find_namespace_packages, setup

setup(
    name="cli-anything-itsaplan",
    version="0.1.0",
    description="CLI-Anything agent-native CLI and local stdio MCP server for It's a Plan",
    packages=find_namespace_packages(include=["cli_anything.*"]),
    package_data={
        "cli_anything.itsaplan": ["skills/*.md", "README.md"],
    },
    include_package_data=True,
    python_requires=">=3.10",
    install_requires=[
        "click>=8.0.0",
    ],
    entry_points={
        "console_scripts": [
            "cli-anything-itsaplan=cli_anything.itsaplan.itsaplan_cli:main",
            "itsaplan-local-mcp=cli_anything.itsaplan.mcp_server:main",
        ],
    },
)
