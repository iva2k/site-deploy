"""Keep checkout links relative and point package readers to the matching release."""

import re
from pathlib import Path

from hatchling.metadata.plugin.interface import MetadataHookInterface


class ReadmeHook(MetadataHookInterface):
    def update(self, metadata):
        readme = (Path(self.root) / "README.md").read_text("utf-8")
        base = f"https://github.com/iva2k/site-hosting/blob/v{metadata['version']}/"
        metadata["readme"] = {
            "content-type": "text/markdown",
            "text": re.sub(r"\]\((?![a-zA-Z][\w+.-]*:|#|/)", f"]({base}", readme),
        }
