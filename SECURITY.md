# Security

## Reporting a problem

If you find a security problem in this project, please do **not** open a public issue.
Contact the maintainer through GitHub ([@Sidharth-godara](https://github.com/Sidharth-godara)) instead,
with the steps to reproduce it. We aim to reply within 7 days.

## What the app does to stay safe

* Every page and API route needs a login. Passwords are stored hashed, never in plain text.
* Demo accounts (`admin` / `admin123`, `citizen` / `citizen123`) exist only when the app runs on your own computer.
  Online they are switched off and deleted.
* Only municipal officials can change a record's status or type.
* Bus sensors send data with a secret key (`X-API-Key`), not a user login.
* Wrong passwords, sign-ups and uploads are rate limited.
* Uploads are limited to images up to 16 MB.

## Before you put it online

Set these as secrets on the server (the Hugging Face deploy script does it for you):
`RDD_SECRET_KEY`, `RDD_ADMIN_USERNAME`, `RDD_ADMIN_PASSWORD`, `RDD_SENSOR_KEY`.
Never commit them to the repository. See section 1a of the README.
