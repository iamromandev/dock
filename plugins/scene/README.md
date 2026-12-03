# dev.dock.scene

Turns a story (`.md` or `.txt`) into a checked JSON scene file with a local Ollama model (through `dev.dock.llm`): one art style, the characters described once, and the story's own text split into ordered scenes, each with a picture prompt and an estimated length. It is the step between `story` and the `image` and `narrate` plugins. Python standard library only, plus the kit.

## Use

```
dock scene fox.md [--scenes N] [-o name.json]
```

- `file` (required): a `.md` or `.txt` file in the in folder (not a symlink). It must be valid UTF-8, not empty, at most `DOCK_SCENE_MAX_BYTES` bytes (default 65536) and at most 30,000 characters once the Markdown markup is removed.
- `--scenes`: a whole number from 1 to 20. Without it the model chooses 3 to 20 scenes (as many as there are sentences, for a story of fewer than 3). It can't be more than the number of sentences.
- `--output` / `-o`: a plain file name; `.json` is added when missing. Default `<name>.scenes.json`. An existing file is never replaced (the run is refused). Saving needs a filesystem with hard-link support (`os.link`).

Result: `{"file": path, "scenes": n}`, and the message "saved fox.scenes.json (6 scenes)".

## How it works

The code removes the Markdown markup (front matter, headings, emphasis, links, code ticks, quotes, bullets, HTML tags) and splits the text into numbered sentences. The model only gets those sentences and returns the style, the characters, and for each scene the first and last sentence number, the characters in it and a description. The code checks that the ranges cover every sentence in order with no gap or overlap, then builds the narration from the original sentences (the model never copies text), the image prompts and the seconds. A bad answer (not JSON, wrong shape, wrong ranges, an unlisted character) is asked for once more; a second bad answer fails with "the model did not return usable scenes" and no file is written. Text from the model has control characters removed.

## Output (version 1)

```json
{
  "version": 1,
  "source": "fox.md",
  "style": "soft watercolor children's book illustration",
  "characters": [{"name": "Fen", "description": "small red fox with a white-tipped tail"}],
  "scenes": [
    {"number": 1, "narration": "Fen lived at the edge of the wood. Every night...",
     "characters": ["Fen"], "description": "a fox den at dusk under tall pines",
     "image_prompt": "soft watercolor...; Fen: small red fox...; a fox den at dusk...", "seconds": 6}
  ]
}
```

- The narrations joined together equal the story's plain text (white space aside).
- `image_prompt` is the style, the description of each character in the scene and the scene description, joined with `; `.
- `seconds` is the narration's word count divided by 2.5, rounded up, at least 2. A placeholder until the video plugin uses the real audio length.
- A story with no characters gets an empty `characters` list.
- Sentence splitting is a heuristic (abbreviations such as `Mr.` and quotes are handled). A wrong split only moves a scene boundary; it never changes the text.

## A pipeline

```
dock story write "a fox who is afraid of the dark" -o fox.md
dock scene fox.md --scenes 4            # fox.scenes.json
# then, for each scene in the file:
dock image "<image_prompt>"             # a picture
dock narrate "<narration>"              # the spoken text
```

## Setup

The model call goes through the `dev.dock.llm` plugin, which must be installed (`dock plugin install plugins/llm`) and is configured with `DOCK_LLM_URL` and `DOCK_LLM_MODEL` (see its README). The model must support the JSON-schema `format` option, as Ollama does (for example `qwen2.5:7b`). The call asks for a 16384-token context.

Permissions: `llm`, `fs:read:in`, `fs:write:cwd`. Environment: `DOCK_SCENE_MAX_BYTES`.

## Develop

`make scene-test`, `make scene-check-ci` (the tests answer `llm.chat` with a fake model; no Docker, Ollama or llm plugin needed).
