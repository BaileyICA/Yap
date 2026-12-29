"""Short release notes shown in the What's new dialog, newest first."""

CHANGES = [
    ("1.12.0", [
        "Make minutes with Claude: open a meeting, click the button, and Claude opens with the transcript and your "
        "instructions. Click Attach, then Send.",
        "Change what it asks for in Settings, under Meeting recordings.",
        "Spoken times get a colon (\"at ten thirty\" becomes 10:30), and words like \"mark\" and \"March\" are no "
        "longer swapped for a similar name in your dictionary.",
    ]),
    ("1.11.0", [
        "Edit by voice: select text, press Ctrl+Alt+J and say \"make this shorter\". Needs Ollama; see Settings.",
        "Automatic paragraphs: pause after a sentence and Yap starts a new one.",
        "Dictation fits in around your cursor, with the right spacing and capitals.",
        "Search everything you've ever dictated on the History page.",
        "Words said twice by accident are removed (\"can you can you\").",
        "Shortcuts work about a second after launch, and you can dictate while the speech model loads.",
        "Dictated words that older versions left in the log are now cleared.",
    ]),
    ("1.10.0", [
        "Live words: see what you're saying above the visual while you talk. Turn it off in Settings.",
        "A new dog: a tri-colour border collie that chases a ball while it transcribes and naps when it's quiet.",
        "With several monitors, the pill opens on the one you're typing on.",
    ]),
    ("1.9.3", [
        "A dictation that can't be pasted is kept in History, and you can start the next one straight away.",
        "Learned fixes keep the full stop or comma after them; \"25 mm\" and \"100 Ah\" are no longer cut as fillers.",
        "Dictated words stay out of the log, and clearing history removes the ones older versions put there.",
        "A screen recording cut off by a crash still plays, and Ctrl alone no longer records after locking the PC.",
    ]),
    ("1.9.2", [
        "If the GPU stops responding (driver reset, sleep), Yap reloads the speech model instead of failing every dictation.",
        "Fixed a crash right after that reload, when Yap switched to the CPU.",
    ]),
    ("1.9.1", [
        "Meetings: if computer audio drops mid-recording, Yap reconnects it and fills the gap with silence.",
        "A tray alert shows when meeting audio or screen capture drops, and again when audio is back.",
    ]),
    ("1.9.0", [
        "New Stats page: words dictated and dictations per day and per week, with bar charts.",
        "Stats keep counting even when history is off; they are seeded from your existing history.",
        "Speaking speed in words a minute, and time saved compared with typing at 40 words a minute.",
    ]),
    ("1.8.2", [
        "Meeting folders show as a tree: a New folder button, meetings indented inside, click to collapse.",
        "Right-click a folder to delete it; its meetings move back to the main list.",
    ]),
    ("1.8.1", [
        "What's new: a short summary of recent versions, shown after an update and in Settings.",
    ]),
    ("1.8.0", [
        "Meetings can be deleted and filed into folders.",
        "Yap now uses its own Windows app identity instead of the old FreeFlow one.",
    ]),
    ("1.7.1", [
        "Choose which monitor to record; it is outlined in red and the pointer is shown.",
        "The app version appears at the bottom of the sidebar.",
    ]),
    ("1.7.0", [
        "After a dictation, Yap offers to learn words you fixed by hand.",
        "A setting turns that learning off.",
    ]),
    ("1.6.0", [
        "Meetings save mic, computer audio and screen video only; no transcription or speaker notes.",
    ]),
    ("1.5.0", [
        "Update banner with one-click install, and a Check now button.",
        "Speech device preference setting, and a bundled CUDA runtime in the Windows release.",
    ]),
]
