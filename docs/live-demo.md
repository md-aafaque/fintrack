# The live demo

**<https://fintrack-live-demo.vercel.app>**

`fin demo --serve` runs the app as a public website that anyone can open with a link. It is read-only,
needs no key and shows the made-up data from `fin demo`. Your own data is never part of it.

## Try it on your computer

```
fin demo --serve --dir live-demo      # builds the demo the first time, then open http://localhost:8000
```

It listens on the whole network, so other devices on your Wi-Fi can open it too. `--port 9000` or the
`PORT` environment variable changes the port. The same in a container, as a host runs it:

```
docker build -t fintrack-demo .
docker run --rm -p 8000:8000 fintrack-demo
```

## What makes it safe to publish

- **Only made-up data.** `fin demo` seals the folder it builds: `.fintrack-demo.json` lists every file with
  its fingerprint. `--serve` doesn't start if there is no seal, or if a file was changed, added or removed.
  It also compares all 1,100 transactions with the generated ones. If something doesn't match, it says what
  and leaves the folder alone. It checks again as soon as anything in the folder changes.
- **Nothing can be changed.** Every request that would write is refused (403), so there is nothing to reset
  between visitors. The Import page doesn't accept files.
- **Ask has no model and runs no visitor's text.** It knows eight questions. What `qwen2.5:3b` replied to
  them was recorded, and the usual code works out the numbers when the server starts. Any other question gets
  a note that this demo has no model.
- **`fin ui` stays private.** It still needs its key and checks the host name. The demo has a request handler
  of its own, so no setting of `fin ui` can make your data public.
- **The image holds the program and the finished demo folder**, and `.dockerignore` keeps everything else out.
  It runs as an unprivileged user and doesn't need to write to the disk.

CI builds the image, runs it with a read-only disk, 512 MB of memory and no privileges, and checks this.

## Put it online

Any host that builds a Dockerfile will do. The demo needs no database, disk or secret, and about 55 MB of
memory. It listens on all interfaces, on the port in `PORT` (8000 if that isn't set).

**Vercel**, where the demo above runs. Running a container is a beta feature there. The free Hobby plan is for
personal, non-commercial use.

1. Open [vercel.com/new](https://vercel.com/new), connect GitHub and import the repository.
2. Choose **Container** as the framework preset.
3. Add an environment variable `PORT` with the value `8000`, which tells Vercel where the server listens.
4. Select **Deploy**. From then on, every merge to `main` updates the website.

The first build takes about a minute and a half. After five minutes without a visitor the server stops, and the next
visitor waits about 4 seconds. The demo above runs in Mumbai (`bom1`), and only `main` is deployed.

Share the project's short address, `<project>.vercel.app`. The longer address of a single deployment can ask
visitors to log in to Vercel.

**Render.** A free web service sleeps after 15 minutes without a visitor, and the next one waits about a minute.
These steps come from its documentation of December 2026 and haven't been tried yet.

1. In the [dashboard](https://dashboard.render.com), select **New > Web Service**, connect GitHub and pick the
   repository.
2. Choose **Docker** as the language and **Free** as the instance type. Render sets `PORT` itself.
3. Select **Deploy web service**.

Open the address in a private window, to see that it works without your login. Then link to it at the top of
the README and in the "About" box of the repository. To take it down, delete the project in the host's settings.

## Change the questions

Edit `QUESTIONS` in `evals/record_demo.py` and run it on a computer with Ollama. It records the replies in
`src/fintrack/live_demo.json`. Add the expected numbers to `tests/test_live_demo.py`, which compares every
answer with the raw transactions. Record them again too when you change the prompts in `ask.py`.
