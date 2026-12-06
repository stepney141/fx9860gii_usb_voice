.PHONY: test song render import-musicxml render-tone calculator clean check-io
.DELETE_ON_ERROR:

PYTHON = uv run --locked python
HOST_CFLAGS = -std=c11 -O2 -Wall -Wextra -Werror
ACCOMPANIMENT ?= 1
VOICE_ENGINE ?= formant
export INPUT OUTPUT MAPPING REPORT ACCOMPANIMENT VOICE_ENGINE

test:
	$(PYTHON) -m unittest discover -s tests -v

check-io:
	@test -n "$$INPUT" && test -n "$$OUTPUT" || { \
		printf '%s\n' 'Specify INPUT=path and OUTPUT=path' >&2; exit 2; }

song: check-io
	mkdir -p -- "$$(dirname -- "$$OUTPUT")"
	$(PYTHON) tools/compile_song.py --output="$$OUTPUT" -- "$$INPUT"

import-musicxml: check-io
	@test -n "$$MAPPING" || { printf '%s\n' 'Specify MAPPING=path' >&2; exit 2; }
	mkdir -p -- "$$(dirname -- "$$OUTPUT")"
	@set --; \
	if [ -n "$$REPORT" ]; then \
		mkdir -p -- "$$(dirname -- "$$REPORT")" || exit; \
		set -- --report="$$REPORT"; \
	fi; \
	$(PYTHON) tools/import_musicxml.py --mapping="$$MAPPING" --output="$$OUTPUT" "$$@" -- "$$INPUT"

render: check-io build-host/render_song
	mkdir -p -- "$$(dirname -- "$$OUTPUT")"
	@score="$$INPUT"; \
	case "$$INPUT" in \
		*.[jJ][sS][oO][nN]) \
			score_dir=$$(mktemp -d) || exit; \
			trap 'rm -rf -- "$$score_dir"' EXIT; \
			score="$$score_dir/preview.CV1"; \
			$(PYTHON) tools/compile_song.py --output="$$score" -- "$$INPUT" || exit; \
			;; \
	esac; \
	build-host/render_song "$$score" "$$OUTPUT" "$$ACCOMPANIMENT" "$$VOICE_ENGINE"

render-tone: build-host/render_synth
	build-host/render_synth build-host/tone.wav 0 3

build-host:
	mkdir -p $@

build-host/render_song: calculator/score.c calculator/song_synth.c tests/render_song.c \
	calculator/score.h calculator/song_synth.h | build-host
	$(CC) $(CPPFLAGS) $(HOST_CFLAGS) $(CFLAGS) -Icalculator $(filter %.c,$^) $(LDFLAGS) -o $@

build-host/render_synth: calculator/synth.c tests/render_synth.c calculator/synth.h | build-host
	$(CC) $(CPPFLAGS) $(HOST_CFLAGS) $(CFLAGS) -Icalculator $(filter %.c,$^) $(LDFLAGS) -o $@

calculator:
	fxsdk build-fx

clean:
	rm -rf build-host build-fx
