"""Small helper nodes for the H3 Studio backend.

H3StudioSaveText surfaces a string (the compiled brief, or the raw prompt actually encoded) in the
/history outputs of a prompt, so the backend can read it without parsing logs.

Loading the pack also routes confidential Generate briefs through the studio (see confidential.py).
"""
from .confidential import install as _install_confidential

_install_confidential()


class H3StudioSaveText:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "text": ("STRING", {"forceInput": True}),
            },
            "optional": {
                "report": ("STRING", {"forceInput": True}),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "save"
    OUTPUT_NODE = True
    CATEGORY = "H3 Studio"
    DESCRIPTION = "Puts the text into this prompt's /history outputs as ui.text (and ui.report when connected)."

    def save(self, text, report=None):
        text = "" if text is None else str(text)
        ui = {"text": [text]}
        if report is not None:
            ui["report"] = [str(report)]
        return {"ui": ui, "result": (text,)}


NODE_CLASS_MAPPINGS = {
    "H3StudioSaveText": H3StudioSaveText,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "H3StudioSaveText": "H3 Studio · Save Text",
}
