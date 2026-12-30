# Zia

Voice agent and planning boards, live at https://zia.sprintevent.co.in. `public/` is the site, `functions/` + `lib/` the Cloudflare Pages backend,
`krefter_server.py` the local copy of that backend (keep both in step). Pushing `main` deploys the live site.

## The whiteboard (/board)

The owner plans here: words in marker, sticky notes, arrows between them. When they say "put this on the board", "draft this" or
"plan this on the board", draw it there instead of writing a document:

    python public/zia-board.py help          the draft format and how to draft well
    python public/zia-board.py show          look at what is already there first
    python public/zia-board.py draft FILE    add items

`/board` is the owner's. Hadriel Albert has their own at `/hadriel/board`: add `--board hadriel`, and use it only when Hadriel is named.

This changes the live board their co-founder also sees. Add to it freely when asked to draft; change or erase existing things only when asked.
To try something out, run `python krefter_server.py` and add `--site http://localhost:8765`.
