## core
# variables
# This file owns no logic. Each target hands off to moon, which runs the project tasks defined in apps/*/moon.yml and plugins/*/moon.yml.
# The exception is repo setup (install-hooks), which is no project's task. cross-* and server-* targets will be added
# here when apps/cross and apps/server land. Tool versions (moon, uv) are in .prototools: run `proto install` once.
MOON := moon
UV := uv

# phony targets
.PHONY: install-hooks install check check-ci test clean help \
	cli-sync cli-install cli-uninstall cli-check cli-check-ci cli-test cli-run cli-clean \
	dm-install dm-check dm-check-ci dm-test dm-clean \
	brain-install brain-check brain-check-ci brain-test brain-clean \
	image-install image-check image-check-ci image-test image-clean \
	music-install music-check music-check-ci music-test music-clean \
	story-install story-check story-check-ci story-test story-clean \
	narrate-install narrate-check narrate-check-ci narrate-test narrate-clean \
	ocr-install ocr-check ocr-check-ci ocr-test ocr-clean ocr-server \
	radio-install radio-check radio-check-ci radio-test radio-clean radio-server \
	extract-install extract-check extract-check-ci extract-test extract-clean \
	convert-install convert-check convert-check-ci convert-test convert-clean \
	web-install web-check web-check-ci web-test web-clean \
	pdf-install pdf-check pdf-check-ci pdf-test pdf-clean \
	transcribe-install transcribe-check transcribe-check-ci transcribe-test transcribe-clean transcribe-server \
	summarize-install summarize-check summarize-check-ci summarize-test summarize-clean \
	find-install find-check find-check-ci find-test find-clean \
	picture-install picture-check picture-check-ci picture-test picture-clean \
	describe-install describe-check describe-check-ci describe-test describe-clean \
	similar-install similar-check similar-check-ci similar-test similar-clean \
	scene-install scene-check scene-check-ci scene-test scene-clean \
	video-install video-check video-check-ci video-test video-clean \
	translate-install translate-check translate-check-ci translate-test translate-clean \
	podcast-install podcast-check podcast-check-ci podcast-test podcast-clean \
	news-install news-check news-check-ci news-test news-clean \
	subtitle-install subtitle-check subtitle-check-ci subtitle-test subtitle-test-docker subtitle-clean \
	dub-install dub-check dub-check-ci dub-test dub-clean \
	thumbnail-install thumbnail-check thumbnail-check-ci thumbnail-test thumbnail-clean \
	clip-install clip-check clip-check-ci clip-test clip-test-docker clip-clean \
	llm-install llm-check llm-check-ci llm-test llm-clean \
	mac-install mac-check mac-check-ci mac-test mac-clean mac-server \
	record-install record-check record-check-ci record-test record-clean record-server \
	plugkit-install plugkit-check plugkit-check-ci plugkit-test plugkit-clean

## repo setup
install-hooks: # Install pre-commit (as a uv tool) and its git hook for this repo. Run once per clone
	$(UV) tool install pre-commit
	$(UV) tool run pre-commit install

## all projects - runs the task in every project that defines it
install: # Install every project's dependencies
	$(MOON) run cli:sync dm:install brain:install image:install music:install story:install narrate:install ocr:install radio:install extract:install convert:install web:install pdf:install transcribe:install summarize:install find:install picture:install describe:install similar:install scene:install video:install translate:install podcast:install news:install subtitle:install dub:install thumbnail:install clip:install llm:install mac:install record:install plugkit:install

check: # Lint (with fixes) and type-check every project
	$(MOON) run :check

check-ci: # Lint and type-check every project without fixing anything. For CI.
	$(MOON) run :check-ci

test: # Run every project's tests (the CLI's need Docker or podman; dm's do not)
	$(MOON) run :test

clean: # Remove Python caches
	$(MOON) run :clean

## cli - delegates to apps/cli/moon.yml
cli-sync: # Install the CLI dependencies into apps/cli/.venv (uv sync)
	$(MOON) run cli:sync

cli-install: # Install the dock command on your PATH (editable, from this checkout)
	$(MOON) run cli:install

cli-uninstall: # Remove the installed dock command
	$(MOON) run cli:uninstall

cli-check: # Lint + typecheck the CLI (fixes what ruff can)
	$(MOON) run cli:check

cli-check-ci: # Lint + typecheck the CLI without fixing anything. For CI.
	$(MOON) run cli:check-ci

cli-test: # Run the CLI tests (needs Docker or podman; stops at once without one)
	$(MOON) run cli:test

cli-run: # Run dock, e.g. make cli-run ARGS="plugin list"
	$(MOON) run cli:run -- $(ARGS)

cli-clean: # Remove the CLI's Python caches
	$(MOON) run cli:clean

## dm - delegates to plugins/dm/moon.yml
dm-install: # Install dm's dev tools
	$(MOON) run dm:install

dm-check: # Lint + typecheck dm (fixes what ruff can)
	$(MOON) run dm:check

dm-check-ci: # Lint + typecheck dm without fixing anything. For CI.
	$(MOON) run dm:check-ci

dm-test: # Run dm's in-process tests (no Docker or podman needed)
	$(MOON) run dm:test

dm-clean: # Remove dm's Python caches
	$(MOON) run dm:clean

## brain - delegates to plugins/brain/moon.yml
brain-install: # Install the brain's dev tools
	$(MOON) run brain:install

brain-check: # Lint + typecheck the brain (fixes what ruff can)
	$(MOON) run brain:check

brain-check-ci: # Lint + typecheck the brain without fixing anything. For CI.
	$(MOON) run brain:check-ci

brain-test: # Run the brain's tests (the test driver answers llm.chat; no Docker, model or llm plugin needed)
	$(MOON) run brain:test

brain-clean: # Remove the brain's Python caches
	$(MOON) run brain:clean

## image - delegates to plugins/image/moon.yml
image-install: # Install the image plugin's dev tools
	$(MOON) run image:install

image-check: # Lint + typecheck the image plugin (fixes what ruff can)
	$(MOON) run image:check

image-check-ci: # Lint + typecheck the image plugin without fixing anything. For CI.
	$(MOON) run image:check-ci

image-test: # Run the image plugin's tests (a local stand-in server; no Docker or GPU needed)
	$(MOON) run image:test

image-clean: # Remove the image plugin's Python caches
	$(MOON) run image:clean

## music - delegates to plugins/music/moon.yml
music-install: # Install the music plugin's dev tools
	$(MOON) run music:install

music-check: # Lint + typecheck the music plugin (fixes what ruff can)
	$(MOON) run music:check

music-check-ci: # Lint + typecheck the music plugin without fixing anything. For CI.
	$(MOON) run music:check-ci

music-test: # Run the music plugin's tests (a local stand-in server; no Docker, GPU or model needed)
	$(MOON) run music:test

music-clean: # Remove the music plugin's Python caches
	$(MOON) run music:clean

## story - delegates to plugins/story/moon.yml
story-install: # Install the story plugin's dev tools
	$(MOON) run story:install

story-check: # Lint + typecheck the story plugin (fixes what ruff can)
	$(MOON) run story:check

story-check-ci: # Lint + typecheck the story plugin without fixing anything. For CI.
	$(MOON) run story:check-ci

story-test: # Run the story plugin's tests (the test driver answers llm.chat; no Docker, GPU or llm plugin needed)
	$(MOON) run story:test

story-clean: # Remove the story plugin's Python caches
	$(MOON) run story:clean

## narrate - delegates to plugins/narrate/moon.yml
narrate-install: # Install the narrate plugin's dev tools
	$(MOON) run narrate:install

narrate-check: # Lint + typecheck the narrate plugin (fixes what ruff can)
	$(MOON) run narrate:check

narrate-check-ci: # Lint + typecheck the narrate plugin without fixing anything. For CI.
	$(MOON) run narrate:check-ci

narrate-test: # Run the narrate plugin's tests (a local stand-in Kokoro server; no Docker, GPU or model needed)
	$(MOON) run narrate:test

narrate-clean: # Remove the narrate plugin's Python caches
	$(MOON) run narrate:clean

## extract - delegates to plugins/extract/moon.yml
extract-install: # Install the extract plugin's dev tools
	$(MOON) run extract:install

extract-check: # Lint + typecheck the extract plugin (fixes what ruff can)
	$(MOON) run extract:check

extract-check-ci: # Lint + typecheck the extract plugin without fixing anything. For CI.
	$(MOON) run extract:check-ci

extract-test: # Run the extract plugin's tests (they drive main.py over stdio; no Docker needed)
	$(MOON) run extract:test

extract-clean: # Remove the extract plugin's Python caches
	$(MOON) run extract:clean

## convert - delegates to plugins/convert/moon.yml
convert-install: # Install the convert plugin's dev tools
	$(MOON) run convert:install

convert-check: # Lint + typecheck the convert plugin (fixes what ruff can)
	$(MOON) run convert:check

convert-check-ci: # Lint + typecheck the convert plugin without fixing anything. For CI.
	$(MOON) run convert:check-ci

convert-test: # Run the convert plugin's tests (they drive main.py over stdio against the host's ffmpeg; no Docker needed)
	$(MOON) run convert:test

convert-clean: # Remove the convert plugin's Python caches
	$(MOON) run convert:clean

## web - delegates to plugins/web/moon.yml
web-install: # Install the web plugin's dev tools
	$(MOON) run web:install

web-check: # Lint + typecheck the web plugin (fixes what ruff can)
	$(MOON) run web:check

web-check-ci: # Lint + typecheck the web plugin without fixing anything. For CI.
	$(MOON) run web:check-ci

web-test: # Run the web plugin's tests (they drive main.py over stdio against a local HTTP server; no Docker or internet needed)
	$(MOON) run web:test

web-clean: # Remove the web plugin's Python caches
	$(MOON) run web:clean

## pdf - delegates to plugins/pdf/moon.yml
pdf-install: # Install the pdf plugin's dev tools
	$(MOON) run pdf:install

pdf-check: # Lint + typecheck the pdf plugin (fixes what ruff can)
	$(MOON) run pdf:check

pdf-check-ci: # Lint + typecheck the pdf plugin without fixing anything. For CI.
	$(MOON) run pdf:check-ci

pdf-test: # Run the pdf plugin's tests (they drive main.py over stdio against generated PDFs; no Docker needed)
	$(MOON) run pdf:test

pdf-clean: # Remove the pdf plugin's Python caches
	$(MOON) run pdf:clean

## transcribe - delegates to plugins/transcribe/moon.yml
transcribe-install: # Install the transcribe plugin's dev tools
	$(MOON) run transcribe:install

transcribe-check: # Lint + typecheck the transcribe plugin (fixes what ruff can)
	$(MOON) run transcribe:check

transcribe-check-ci: # Lint + typecheck the transcribe plugin without fixing anything. For CI.
	$(MOON) run transcribe:check-ci

transcribe-test: # Run the transcribe plugin's tests (a stand-in Whisper server and fake ffmpeg; no Docker, GPU or model needed)
	$(MOON) run transcribe:test

transcribe-clean: # Remove the transcribe plugin's Python caches
	$(MOON) run transcribe:clean

transcribe-server: # Start the host-side Whisper server the transcribe plugin calls (Apple Silicon only; Ctrl-C stops it)
	$(UV) run --project plugins/transcribe/server python plugins/transcribe/server/src/serve.py

## ocr - delegates to plugins/ocr/moon.yml
ocr-install: # Install the ocr plugin's dev tools
	$(MOON) run ocr:install

ocr-check: # Lint + typecheck the ocr plugin (fixes what ruff can)
	$(MOON) run ocr:check

ocr-check-ci: # Lint + typecheck the ocr plugin without fixing anything. For CI.
	$(MOON) run ocr:check-ci

ocr-test: # Run the ocr plugin's tests (a local stand-in OCR server; no Docker, GPU or model needed)
	$(MOON) run ocr:test

ocr-clean: # Remove the ocr plugin's Python caches
	$(MOON) run ocr:clean

ocr-server: # Start the host-side Unlimited-OCR server the ocr plugin calls (Ctrl-C stops it)
	$(UV) run --project plugins/ocr/server python plugins/ocr/server/src/serve.py

## radio - delegates to plugins/radio/moon.yml
radio-install: # Install the radio plugin's dev tools
	$(MOON) run radio:install

radio-check: # Lint + typecheck the radio plugin (fixes what ruff can)
	$(MOON) run radio:check

radio-check-ci: # Lint + typecheck the radio plugin without fixing anything. For CI.
	$(MOON) run radio:check-ci

radio-test: # Run the radio plugin's tests (stand-in player server and directory; no ffplay, Docker or internet needed)
	$(MOON) run radio:test

radio-clean: # Remove the radio plugin's Python caches
	$(MOON) run radio:clean

radio-server: # Start the host-side radio player server the radio plugin calls (needs ffplay; Ctrl-C stops it)
	$(UV) run --project plugins/radio/server python plugins/radio/server/src/serve.py

## summarize - delegates to plugins/summarize/moon.yml
summarize-install: # Install the summarize plugin's dev tools
	$(MOON) run summarize:install

summarize-check: # Lint + typecheck the summarize plugin (fixes what ruff can)
	$(MOON) run summarize:check

summarize-check-ci: # Lint + typecheck the summarize plugin without fixing anything. For CI.
	$(MOON) run summarize:check-ci

summarize-test: # Run the summarize plugin's tests (the test driver answers llm.chat; no Docker, GPU or llm plugin needed)
	$(MOON) run summarize:test

summarize-clean: # Remove the summarize plugin's Python caches
	$(MOON) run summarize:clean

## find - delegates to plugins/find/moon.yml
find-install: # Install the find plugin's dev tools
	$(MOON) run find:install

find-check: # Lint + typecheck the find plugin (fixes what ruff can)
	$(MOON) run find:check

find-check-ci: # Lint + typecheck the find plugin without fixing anything. For CI.
	$(MOON) run find:check-ci

find-test: # Run the find plugin's tests (no Docker or model needed)
	$(MOON) run find:test

find-clean: # Remove the find plugin's Python caches
	$(MOON) run find:clean

## picture - delegates to plugins/picture/moon.yml
picture-install: # Install the picture plugin's dev tools
	$(MOON) run picture:install

picture-check: # Lint + typecheck the picture plugin (fixes what ruff can)
	$(MOON) run picture:check

picture-check-ci: # Lint + typecheck the picture plugin without fixing anything. For CI.
	$(MOON) run picture:check-ci

picture-test: # Run the picture plugin's tests (they make their own images; no Docker needed)
	$(MOON) run picture:test

picture-clean: # Remove the picture plugin's Python caches
	$(MOON) run picture:clean

## describe - delegates to plugins/describe/moon.yml
describe-install: # Install the describe plugin's dev tools
	$(MOON) run describe:install

describe-check: # Lint + typecheck the describe plugin (fixes what ruff can)
	$(MOON) run describe:check

describe-check-ci: # Lint + typecheck the describe plugin without fixing anything. For CI.
	$(MOON) run describe:check-ci

describe-test: # Run the describe plugin's tests (no Docker or model needed)
	$(MOON) run describe:test

describe-clean: # Remove the describe plugin's Python caches
	$(MOON) run describe:clean

## similar - delegates to plugins/similar/moon.yml
similar-install: # Install the similar plugin's dev tools
	$(MOON) run similar:install

similar-check: # Lint + typecheck the similar plugin (fixes what ruff can)
	$(MOON) run similar:check

similar-check-ci: # Lint + typecheck the similar plugin without fixing anything. For CI.
	$(MOON) run similar:check-ci

similar-test: # Run the similar plugin's tests (they make their own images, no Docker needed)
	$(MOON) run similar:test

similar-clean: # Remove the similar plugin's Python caches
	$(MOON) run similar:clean

## scene - delegates to plugins/scene/moon.yml
scene-install: # Install the scene plugin's dev tools
	$(MOON) run scene:install

scene-check: # Lint + typecheck the scene plugin (fixes what ruff can)
	$(MOON) run scene:check

scene-check-ci: # Lint + typecheck the scene plugin without fixing anything. For CI.
	$(MOON) run scene:check-ci

scene-test: # Run the scene plugin's tests (the tests answer llm.chat with a fake model; no Docker, GPU or llm plugin needed)
	$(MOON) run scene:test

scene-clean: # Remove the scene plugin's Python caches
	$(MOON) run scene:clean

## video - delegates to plugins/video/moon.yml
video-install: # Install the video plugin's dev tools
	$(MOON) run video:install

video-check: # Lint + typecheck the video plugin (fixes what ruff can)
	$(MOON) run video:check

video-check-ci: # Lint + typecheck the video plugin without fixing anything. For CI.
	$(MOON) run video:check-ci

video-test: # Run the video plugin's tests (fake image and narrate servers; the ffmpeg test is skipped without ffmpeg; no Docker or GPU needed)
	$(MOON) run video:test

video-clean: # Remove the video plugin's Python caches
	$(MOON) run video:clean

## translate - delegates to plugins/translate/moon.yml
translate-install: # Install the translate plugin's dev tools
	$(MOON) run translate:install

translate-check: # Lint + typecheck the translate plugin (fixes what ruff can)
	$(MOON) run translate:check

translate-check-ci: # Lint + typecheck the translate plugin without fixing anything. For CI.
	$(MOON) run translate:check-ci

translate-test: # Run the translate plugin's tests (the test driver answers llm.chat; no Docker, GPU or llm plugin needed)
	$(MOON) run translate:test

translate-clean: # Remove the translate plugin's Python caches
	$(MOON) run translate:clean

## podcast - delegates to plugins/podcast/moon.yml
podcast-install: # Install the podcast plugin's dev tools
	$(MOON) run podcast:install

podcast-check: # Lint + typecheck the podcast plugin (fixes what ruff can)
	$(MOON) run podcast:check

podcast-check-ci: # Lint + typecheck the podcast plugin without fixing anything. For CI.
	$(MOON) run podcast:check-ci

podcast-test: # Run the podcast plugin's tests (the test driver answers llm.chat and a fake narrate server answers /speak; no Docker, GPU or llm plugin needed)
	$(MOON) run podcast:test

podcast-clean: # Remove the podcast plugin's Python caches
	$(MOON) run podcast:clean

## news - delegates to plugins/news/moon.yml
news-install: # Install the news plugin's dev tools
	$(MOON) run news:install

news-check: # Lint + typecheck the news plugin (fixes what ruff can)
	$(MOON) run news:check

news-check-ci: # Lint + typecheck the news plugin without fixing anything. For CI.
	$(MOON) run news:check-ci

news-test: # Run the news plugin's tests (the plugin's stdio tests need no Docker, network or llm plugin; the server's own tests are run in plugins/news/server)
	$(MOON) run news:test

news-clean: # Remove the news plugin's Python caches
	$(MOON) run news:clean

## subtitle - delegates to plugins/subtitle/moon.yml
subtitle-install: # Install the subtitle plugin's dev tools
	$(MOON) run subtitle:install

subtitle-check: # Lint + typecheck the subtitle plugin (fixes what ruff can)
	$(MOON) run subtitle:check

subtitle-check-ci: # Lint + typecheck the subtitle plugin without fixing anything. For CI.
	$(MOON) run subtitle:check-ci

subtitle-test: # Run the subtitle plugin's tests (need ffmpeg on PATH, no Docker; the burn tests are skipped without a libass build)
	$(MOON) run subtitle:test

subtitle-test-docker: # Run the subtitle tests inside an image with libass (needs Docker or podman); the burn tests must run, not skip
	docker build -f plugins/subtitle/Dockerfile.test -t dock-subtitle-test .
	docker run --rm -e SUBTITLE_REQUIRE_LIBASS=1 dock-subtitle-test

subtitle-clean: # Remove the subtitle plugin's Python caches
	$(MOON) run subtitle:clean

## clip - delegates to plugins/clip/moon.yml
clip-install: # Install the clip plugin's dev tools
	$(MOON) run clip:install

clip-check: # Lint + typecheck the clip plugin (fixes what ruff can)
	$(MOON) run clip:check

clip-check-ci: # Lint + typecheck the clip plugin without fixing anything. For CI.
	$(MOON) run clip:check-ci

clip-test: # Run the clip plugin's tests (need ffmpeg on PATH, no Docker; the caption tests are skipped without a libass build)
	$(MOON) run clip:test

clip-test-docker: # Run the clip tests inside an image with libass (needs Docker or podman); the caption tests must run, not skip
	docker build -f plugins/clip/Dockerfile.test -t dock-clip-test .
	docker run --rm -e CLIP_REQUIRE_LIBASS=1 dock-clip-test

clip-clean: # Remove the clip plugin's Python caches
	$(MOON) run clip:clean

## dub - delegates to plugins/dub/moon.yml
dub-install: # Install the dub plugin's dev tools
	$(MOON) run dub:install

dub-check: # Lint + typecheck the dub plugin (fixes what ruff can)
	$(MOON) run dub:check

dub-check-ci: # Lint + typecheck the dub plugin without fixing anything. For CI.
	$(MOON) run dub:check-ci

dub-test: # Run the dub plugin's tests (fake Whisper and narrate servers, no Docker or GPU)
	$(MOON) run dub:test

dub-clean: # Remove the dub plugin's Python caches
	$(MOON) run dub:clean

## thumbnail - delegates to plugins/thumbnail/moon.yml
thumbnail-install: # Install the thumbnail plugin's dev tools
	$(MOON) run thumbnail:install

thumbnail-check: # Lint + typecheck the thumbnail plugin (fixes what ruff can)
	$(MOON) run thumbnail:check

thumbnail-check-ci: # Lint + typecheck the thumbnail plugin without fixing anything. For CI.
	$(MOON) run thumbnail:check-ci

thumbnail-test: # Run the thumbnail plugin's tests (a fake image server and a stand-in llm host, no Docker or GPU)
	$(MOON) run thumbnail:test

thumbnail-clean: # Remove the thumbnail plugin's Python caches
	$(MOON) run thumbnail:clean

## llm - delegates to plugins/llm/moon.yml
llm-install: # Install the llm plugin's dev tools
	$(MOON) run llm:install

llm-check: # Lint + typecheck the llm plugin (fixes what ruff can)
	$(MOON) run llm:check

llm-check-ci: # Lint + typecheck the llm plugin without fixing anything. For CI.
	$(MOON) run llm:check-ci

llm-test: # Run the llm plugin's tests (the test driver answers llm.chat; no Docker, GPU or llm plugin needed)
	$(MOON) run llm:test

llm-clean: # Remove the llm plugin's Python caches
	$(MOON) run llm:clean

## mac - delegates to plugins/mac/moon.yml
mac-install: # Install the mac plugin's dev tools
	$(MOON) run mac:install

mac-check: # Lint + typecheck the mac plugin (fixes what ruff can)
	$(MOON) run mac:check

mac-check-ci: # Lint + typecheck the mac plugin without fixing anything. For CI.
	$(MOON) run mac:check-ci

mac-test: # Run the mac plugin's tests (the real helper on a temporary home with a fake Trash; no Docker needed)
	$(MOON) run mac:test

mac-clean: # Remove the mac plugin's Python caches (not a cleanup of this Mac: that is `dock mac clean`)
	$(MOON) run mac:clean

mac-server: # Start the host-side helper the mac plugin calls (macOS 15 or later; Ctrl-C stops it)
	plugins/mac/server/start.sh --data-dir "$${DOCK_HOME:-$$HOME/.dock}/data/dev.dock.mac"

# help
help:
	@grep -E '^[a-zA-Z_-]+:.*?#' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?#"}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

## record - delegates to plugins/record/moon.yml
record-install: # Install the record plugin's dev tools
	$(MOON) run record:install

record-check: # Lint + typecheck the record plugin (fixes what ruff can)
	$(MOON) run record:check

record-check-ci: # Lint + typecheck the record plugin without fixing anything. For CI.
	$(MOON) run record:check-ci

record-test: # Run the record plugin's tests (the real helper with a stand-in recorder; no microphone or Docker needed)
	$(MOON) run record:test

record-clean: # Remove the record plugin's Python caches (kept recordings stay: `dock record discard` deletes those)
	$(MOON) run record:clean

record-server: # Start the host-side helper the record plugin calls (macOS, needs ffmpeg; Ctrl-C stops it)
	plugins/record/server/start.sh --data-dir "$${DOCK_HOME:-$$HOME/.dock}/data/dev.dock.record"

## plugkit - delegates to packages/py/plugkit/moon.yml
plugkit-install: # Install the plugin kit's dev tools
	$(MOON) run plugkit:install

plugkit-check: # Lint + typecheck the plugin kit (fixes what ruff can)
	$(MOON) run plugkit:check

plugkit-check-ci: # Lint + typecheck the plugin kit without fixing anything. For CI.
	$(MOON) run plugkit:check-ci

plugkit-test: # Run the plugin kit's tests (stand-in servers and a sample plugin; no Docker needed)
	$(MOON) run plugkit:test

plugkit-clean: # Remove the plugin kit's Python caches
	$(MOON) run plugkit:clean
