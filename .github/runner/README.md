# Self-hosted CI runners

CI and image publishing can run on a machine we own instead of GitHub's. GitHub still schedules the jobs and shows the results; the runners connect out to GitHub over HTTPS and wait for work, so there are no ports to open.

The workflows use GitHub-hosted runners until the repository variable `CI_RUNNER` is `self-hosted`. Then every job runs on runners labelled `self-hosted`, `linux` and `sonara`, except pull requests from forks, which always go to GitHub-hosted runners.

## The machine

- Debian 12 or Ubuntu 22.04 or later, x86_64 or arm64, with systemd.
- 4 cores, 8 GB of memory and 60 GB of disk at least. With 16 GB, the end-to-end tests and the ARM64 image build can run side by side. On an x86 machine the ARM64 build is emulated and slow; an arm64 machine builds it natively.
- **Give CI a machine or a VM of its own.** Jobs use Docker, and Docker access is root on that machine. Don't use your everyday computer, and don't use WSL on it: WSL mounts your Windows drives under `/mnt`, so a job could read or change them. On Windows 11 Pro, a Hyper-V VM works (Hyper-V Manager → Quick Create → Ubuntu). Keep no secrets on the machine.

## Public repository

GitHub advises against self-hosted runners on public repositories because a pull request from a fork could run its own code on them. Here:

- Fork pull requests run on GitHub-hosted runners. The runner is chosen in each workflow's `runs-on`.
- No workflow uses `pull_request_target`. Don't add one.
- In Settings → Actions → General, set fork pull request workflows to "Require approval for all external contributors".

## Install

1. Get a registration token. Use Settings → Actions → Runners → New self-hosted runner, where the token is in the `config.sh` command, or run:
   ```bash
   gh api -X POST repos/Open-Sonara/Sonara/actions/runners/registration-token --jq .token
   ```
   The token is valid for an hour.
2. On the machine:
   ```bash
   git clone https://github.com/Open-Sonara/Sonara.git
   sudo RUNNER_TOKEN=<token> bash Sonara/.github/runner/setup.sh
   ```
3. Check that the runners show as Idle under Settings → Actions → Runners.
4. Set the variable. Use Settings → Secrets and variables → Actions → Variables → `CI_RUNNER` = `self-hosted`, or run:
   ```bash
   gh variable set CI_RUNNER --body self-hosted --repo Open-Sonara/Sonara
   ```
   Delete the variable to go back to GitHub-hosted runners.

| Option | Default | |
|--------|---------|---|
| `--count N` | 2 | Runners on this machine, so jobs at a time |
| `--cpu-quota P%` | all cores but one | CPU cap for all runners together, e.g. `300%` |
| `--memory-max SIZE` | ¾ of memory | Memory cap for all runners together, e.g. `12G` |
| `--labels LIST` | `sonara` | Extra labels |
| `--url URL` | this repository | `https://github.com/Open-Sonara` registers the runners for the whole organization (see below) |

Running the script again is safe. It updates the packages and adds runners up to `--count`, and registered runners stay as they are.

## On a Docker host or Portainer

No dedicated machine? [docker-compose.yml](docker-compose.yml) runs the runner as a container on a Docker host you already have.

1. Get a registration token, as in step 1 above.
2. In Portainer, go to **Stacks → Add stack** and name it `sonara-ci-runner`. Use the Web editor with the contents of `docker-compose.yml`, or the Repository method with compose path `.github/runner/docker-compose.yml`. Add the environment variable `RUNNER_TOKEN=<token>`, then deploy. Without Portainer, run `RUNNER_TOKEN=<token> docker compose up -d` in this folder.
3. Once the runner shows as Idle, set `CI_RUNNER` to `self-hosted`, as in step 4 above.

How it differs from setup.sh:
- The token is only needed the first time. The registration is kept in `/srv/sonara-ci/config` on the host, and the runner stays registered when the container stops. To remove it, delete it under Settings → Actions → Runners and empty that folder.
- The runner runs jobs as root. Jobs install Chromium's libraries themselves, and the end-to-end stack runs Sonara as user 1000.
- The runner uses the host's network, so jobs reach their containers on `localhost`. Its work folder has the same path, `/srv/sonara-ci/work`, inside and outside the container.
- It runs one job at a time. For two at once, add a second service with another `RUNNER_NAME` and its own work folder.
- The same caution applies as for setup.sh: the runner controls the host's Docker, and Docker access is root on that host. If the machine holds things you care about, such as family photos or a NAS, give CI a VM on it instead.

## What setup.sh does

- Installs git, jq and build tools, plus FFmpeg and fpcalc so the server tests that need them run. It installs Docker with the compose and buildx plugins from download.docker.com, then Chromium's system libraries for Playwright, because jobs have no sudo.
- Creates the `gha-runner` user and adds it to the `docker` group.
- Downloads the latest GitHub Actions runner and checks it against the checksum in the release notes. It registers runners under `/opt/actions-runner/runner-N` and runs each as a systemd service.
- Puts the runners in `sonara-ci.slice` with a CPU and memory cap. This keeps the machine responsive. The cap covers the runners and what they run directly, such as tests and the web build. Docker builds and the end-to-end stack run under Docker's daemon and are not capped. To limit everything, size a VM for CI.
- Adds a weekly timer, `sonara-ci-prune.timer`, that removes Docker images and build cache older than a week.

## Organization-wide runners

With `--url https://github.com/Open-Sonara`, the runners also serve the other Open-Sonara repositories. Those repositories' workflows have to ask for the `sonara` label too. Organization runners start in the Default runner group, which doesn't serve public repositories until you turn on "Allow public repositories" in Organization settings → Actions → Runner groups → Default.

For the container runner, set `RUNNER_SCOPE=org` next to `RUNNER_TOKEN`, with a token from Organization settings → Actions → Runners → New runner (or `gh api -X POST orgs/Open-Sonara/actions/runners/registration-token --jq .token`). A runner that is already registered for this repository keeps that registration: delete it under the repository's Settings → Actions → Runners and empty `/srv/sonara-ci/config` first.

[Sonara-Desktop](https://github.com/Open-Sonara/Sonara-Desktop) uses these runners when its own `CI_RUNNER` variable is `self-hosted`. It asks for the labels `self-hosted`, `linux`, `x64` and `sonara`. GitHub adds the architecture label automatically. The runner has to be x86_64, because the Windows installers are cross-built with a portable Wine that only exists for x86_64. Its Electron tests need a virtual display: setup.sh installs `xvfb`, and on the container runner the job installs it.

## Day to day

- Logs: `journalctl -u 'actions.runner.*' -f`
- Runners update themselves.
- Runners are persistent: workspaces, uv's and pnpm's caches, downloaded tools and Docker layers carry over between jobs, which is why they're fast. The end-to-end job stops its stack (Compose project `sonara-ci`, so it never touches a Sonara deployment on the same machine) and cleans up after itself.
- A new Playwright version that needs more system libraries fails with "Host system is missing dependencies". Run `setup.sh` again.
- To remove the runners, get a removal token with `gh api -X POST repos/Open-Sonara/Sonara/actions/runners/remove-token --jq .token`, then run `sudo RUNNER_TOKEN=<token> bash setup.sh --remove`.
- GitHub still sends out the jobs. If the account is locked for billing, jobs may not start, even on these runners.
