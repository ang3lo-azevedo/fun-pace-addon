# Fun Pace addon

A Stremio and AIOStreams addon for [Fun Pace](https://docs.google.com/spreadsheets/d/1LYxp1i5FldNiKdL8BKaQ3T8EeueCSpgDWvN51kCBcKI):
One Piece's filler arcs, cut to fit between One Pace's. One series, with a season per arc.

```
https://ang3lo-azevedo.github.io/fun-pace-addon/manifest.json
```

It is unofficial and hosts no videos: the streams are the project's own Google Drive files, so no
debrid service is needed. Google blocks a file for a while when it is played too often.

Episodes published without subtitles get the English ones from
[fun-pace-public-subtitles](https://github.com/ang3lo-azevedo/fun-pace-public-subtitles) once they
have a release there.

## How it works

`build.py` lists the Drive folder, reads the project's sheet and writes the addon as plain files,
which GitHub Actions publishes every day. New episodes and versions need nothing. If the folder
or the sheet cannot be read, the last good version stays.

- Episode ids come from the file names without the version (`fp_ice_hunter_01`), so a new version
  is still the same episode.
- `trakt.json` says which One Piece episodes on Trakt each cut replaces. The project says it per
  arc, so where an arc has fewer cuts than episodes they are spread evenly over them.
- `COVERS` in `build.py` corrects the sheet where needed.

```bash
python3 -I build.py   # writes dist/
```
