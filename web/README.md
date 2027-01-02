# PIO playground

A web page where you paste an RP2040 `.pio` program (or a GitHub link to one) and see what happens when it runs on Kairos. It shows how each instruction got translated, then runs the original on the PIO reference and the translation on the Kairos model with the same inputs, and draws both sets of pins with the first difference marked.

There's no server. The page runs the actual Python files from `tools/` in the browser with [Pyodide](https://pyodide.org) (pinned to 314.0.8). `build.py` copies them over without changing anything, so there's no second version of the simulator to keep in sync.

## running it

```
python web/build.py --serve
```

Then open http://localhost:8000. Opening `index.html` straight from disk won't work because browsers block workers on `file://`. First load downloads about 10 MB of Python.

To host it, run `python web/build.py` and upload `web/dist/` anywhere that serves static files. It isn't committed.

You can link to a program with `#example=ws2812` or `#url=https://github.com/.../something.pio`.

## the setup box

This is the annoying part. A `.pio` file only has the instructions. Which pins it uses, the shift direction, autopull and so on are all in the C code. So the page guesses:

- it reads the `% c-sdk` block if there is one
- it looks at which pin groups the program uses, and picks Kairos pins for them
- it lists whatever it wasn't sure about

**Check the guess before you trust the result.** With the wrong setup, both sides run the wrong thing and can still match. The `Example` menu uses the hand-written setups from `tools/pio_corpus.py`, so those don't have this problem.

The fields are the same ones as `pio2kairos.py --setup`, except you can write pin names (`"uo0"`) as well as numbers.

## reading the result

- **Identical**: every pin, IRQ flag and RX word is the same on every clock
- **Same waveform, different start**: Kairos is 1 or 2 clocks early the whole way through (usually autopull). Use "Draw Kairos" to line them up
- **Same data, different timing**: only for the SPI examples, which compare decoded bytes
- **Differs**: a real difference, or one of the gaps in `docs/pio-compatibility.md`

If Kairos can't run the program you still get the report and the original's waveform.

## files

- `build.py`: makes `dist/` (`--check` tells you if it's out of date)
- `static/playground.py`: turns the form into a `pio_cosim` case and the result into JSON
- `static/setup_guess.py`: the setup guessing
- `static/worker.js`, `app.js`, `wave.js`: loading Pyodide, the form, the waveform drawing
- `test_playground.py`: `python -m pytest -q web`, runs without a browser
