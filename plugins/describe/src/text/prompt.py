"""What the vision model is asked for each image. The wording passed a trial on real pictures: a change needs another."""

VERSION = 1  # part of what a remembered answer is filed under: goes up with every change here or to the image's size
MODEL = "qwen2.5vl:7b"
NUM_CTX = 4096
TIMEOUT = 180  # seconds for one image, loading the model included

SYSTEM = (
    "You describe one picture so that its owner can find it again by searching for words. Answer in English. "
    'description: one or two full sentences with a verb, such as "A dog sleeps on a red sofa near a window.",'
    " never a list of words; the main subject first, then what else matters and the place. Say only what can "
    "be seen; if you are unsure what something is, say what it looks like. People: only in general terms, "
    'such as "a man holding a baby". Never name anyone or guess at ethnicity, religion or health. keywords: 5'
    " to 8 different words someone might search for. text: words that can be read clearly in the picture, "
    "copied exactly, at most 15; empty if there are none."
)
TEXT = "Describe this picture."
SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string", "maxLength": 400},
        "keywords": {"type": "array", "items": {"type": "string", "maxLength": 40}, "minItems": 3, "maxItems": 10},
        "text": {"type": "string", "maxLength": 200},
    },
    "required": ["description", "keywords", "text"],
}
