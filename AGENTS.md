# Agents

## No recording may ever get lost

This is the most important rule in this project. It comes before speed, simplicity and disk space.

- Sound goes to disk while it is being spoken, and all of it is there before the recording is sent anywhere.
- No failure may cost speech: not the model, the server, the paste, the microphone, a crash or a power cut. What failed is transcribed again by itself.
- A cancelled recording is kept too. Only a press under 0.3 s, too short to hold speech, is removed.
- Nothing deletes recordings: no cleanup, no size limit, no setting that turns saving off.
- If saving itself fails, say so at once, where the user sees it, and try again at the end. If that fails too, still transcribe the recording: it is the only way left to rescue the speech.

`archive.py` holds this up and `tests/test_archive.py` proves it, down to killing the app in the middle of a recording. A new way for a recording to end needs a test there showing that its sound survives.
