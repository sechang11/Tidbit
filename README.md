# Tidbit

A personal home page for things worth remembering: quotes, studies, ideas, anything.
Save an entry with its source, tick "On home", and it comes back as a random flash
card next to a fact of the moment.

One-minute stories and quotes come from built-in topics (`static/facts.json`). Choose which topics
reach the home page under "Knowledge".

Python standard library only. Nothing to install, no build step.

## Host it on Railway

1. Create a project from this GitHub repo. The first deploy stops with a message
   until the next two steps are done. That is expected.
2. Right-click the project canvas, create a volume, attach it to the service, and
   use `/data` as the mount path. Your entries live there.
3. In the service's variables, add `TIDBIT_PASSWORD` with a long password
   (12 characters or more), and deploy.
4. In Settings, under Networking, generate a domain. Open it and log in.

Changing `TIDBIT_PASSWORD` logs every device out.

## Run it on your own computer

```
python server.py --open
```

It opens at http://localhost:5178 without a login. "Phone access" in the app lets
other devices on your home network in, with a password. On Windows, `start.bat` does
the same, and `start-with-windows.bat` keeps it running in the background.

## Backups

"Backup" in the app downloads all entries as a database file, without the password.
To use one on your own computer, save it as `ideas.db` next to `server.py`.
