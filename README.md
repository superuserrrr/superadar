<p align="center"><img src="static/icon.png" width="56" height="56" alt=""></p>
<h1 align="center">SuperRadar</h1>
<p align="center"><strong>Your daily newspaper, hosted on your Synology.</strong></p>

SuperRadar builds a Spanish-language edition from public feeds. It learns from what you read, save and rate, and translates selected English sources on the NAS itself.

**[Download for Synology DS224+](https://github.com/superuserrrr/superadar/releases/download/v0.1.11/superradar-0.1.11-actualizacion-amd64.tar)** · [Release notes](https://github.com/superuserrrr/superadar/releases/tag/v0.1.11) · [Leer en español](README.es.md)

![SuperRadar's daily edition in dark mode with topic filters, story scores and feedback controls](docs/superradar-edition.png)

*Desktop edition with sample headlines.*

## The daily edition

- **A daily edition.** SuperRadar publishes from 06:00 Madrid time and aims for five to ten featured stories when enough candidates meet your threshold. The eight topics cover iOS and macOS, AI, Bitcoin, Spanish tax and economics, insurance, nuclear energy, quantum computing and Synology.
- **Learning on your NAS.** Ratings, saves and reads adjust the ranking. About 20% of the edition is available for related discoveries when enough stories qualify. In Settings, you can review the signals, adopt suggested interests or reset learning.
- **Practical technology coverage.** Find iPhone and Mac app reviews, stable iOS and macOS releases, and official update notes for Synology Photos and Drive Server on the DS224+.
- **A reader and personal library.** Read the text supplied by each source, open the original, dismiss a headline or save it for later. SuperRadar groups duplicate coverage, remembers your reading position and keeps saved stories during cleanup.
- **Spanish on Mac and iPhone.** The layout adapts to both screens and supports light and dark modes. The bundled CPU model translates selected English titles, excerpts and article text.

## Install on Synology DSM

The `linux/amd64` image for the DS224+ includes the local translation model. Install **Container Manager** from DSM's **Package Center**, then import the downloaded TAR from **Image → Add → Add from File**. [Download the 0.1.11 TAR](https://github.com/superuserrrr/superadar/releases/download/v0.1.11/superradar-0.1.11-actualizacion-amd64.tar)

1. Save `docker-compose.yml` in a new project folder under the NAS's `docker` shared folder. [Download the Compose file](https://raw.githubusercontent.com/superuserrrr/superadar/v0.1.11/docker-compose.yml)
2. Under `services.superradar`, replace the entire `build` block with `image: superradar:0.1.11`.
3. To reach SuperRadar from your Mac or iPhone on the private network, set `ports` as shown below. Replace `192.168.1.10` with your NAS's LAN address.

   ```yaml
       ports:
         - "192.168.1.10:8787:8787"
   ```

4. In **Container Manager → Project → Create**, choose the project folder and its Compose file. Start the project and open `http://192.168.1.10:8787` with your NAS's address.

## Update an existing project

1. Import the 0.1.11 TAR in **Container Manager → Image → Add → Add from File**.
2. Edit the existing project's YAML and set `image: superradar:0.1.11` in the `superradar` service. Replace the `build` block if the project currently builds from source. Keep the same project name, network settings and `radar-data:/app/data` volume. Remove `pids_limit` if it is present in your YAML.
3. Apply the configuration and start the project. Open SuperRadar and check the version in the footer.

## Private access

SuperRadar opens without a password by default. Keep access on a trusted private network and leave router port forwarding disabled. Anyone who can reach the app in direct access mode can see the edition, library and settings. The default Compose binding is `127.0.0.1` for access through a local reverse proxy.

Use the Spanish guide for configuration and development details. [Spanish documentation](README.es.md) · [Source catalog](config/sources.json) · [Project decisions](AGENTS.md)
