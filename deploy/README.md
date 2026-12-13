# FIOS always on (Oracle Cloud Always Free)

FIOS runs 24/7 on a free Oracle Cloud server: it records, locks and scores every trading day, whether or not
your computer is on. You open it from any browser (computer or phone) with a password, and your computer keeps a
synced copy of all the records in its FIOS folder.

Cost: Rs 0. Oracle asks for a card at sign-up to check your identity; Always Free resources are not charged.

## 1. Create the server (about 15 minutes, once)

1. Sign up at https://www.oracle.com/cloud/free/. Home region: **India South (Hyderabad)** or **India West
   (Mumbai)**. It cannot be changed later.
2. Menu > Compute > Instances > **Create instance**.
   - Image: **Canonical Ubuntu 24.04**.
   - Shape: **Ampere > VM.Standard.A1.Flex, 1 OCPU, 2 GB memory**. If it says "out of capacity", try again
     later or choose **VM.Standard.E2.1.Micro** (AMD, 1 GB), which also works.
     (Why so small: Oracle reclaims free servers that look idle for a week. At 2 GB FIOS keeps memory use
     around 30%, above the 20% idle mark.)
   - SSH keys: **Generate a key pair for me** and **download the private key**. Keep it safe.
   - Create. Note the **Public IP address**.
3. Open the web ports: on the instance page > the subnet link > the **Default Security List** > **Add Ingress
   Rules**: Source CIDR `0.0.0.0/0`, TCP, destination port `80`. Add a second one for port `443`.

## 2. A read-only GitHub token (the FIOS code is in a private repository)

GitHub > Settings > Developer settings > Personal access tokens > **Fine-grained tokens** > Generate new token:
repository access **Only select repositories: fios1**, permissions **Contents: Read-only**, expiry 1 year.
Copy the token (it starts with `github_pat_`).

## 3. Install FIOS on the server (about 5 minutes)

On your computer, open a terminal (Windows: PowerShell; Mac: Terminal):

```bash
ssh -i path/to/the-downloaded-key.key ubuntu@YOUR_PUBLIC_IP
```

(On Mac/Linux, first: `chmod 600 path/to/the-downloaded-key.key`.) Then, on the server:

```bash
read -rsp "GitHub token: " T; echo; curl -fsSL -H "Authorization: Bearer $T" https://raw.githubusercontent.com/vaibhavduggal/fios1/claude/admiring-edison-h324vd/deploy/oracle_setup.sh -o setup.sh && FIOS_GH_TOKEN=$T bash setup.sh
```

It asks for your Jev (TypeSafe) key, installs everything, and prints your FIOS address
(`https://<ip>.sslip.io`) and password. To bring your Vercel history along, put `FIOS_BLOB_TOKEN=<token> `
in front of `bash setup.sh` (the `BLOB_READ_WRITE_TOKEN` from Vercel > Storage > fios-ledger).

## 4. Your computer

In the FIOS folder's `fios.env` add the two lines the setup printed:

```
FIOS_SERVER=https://<ip>.sslip.io
FIOS_SERVER_PASSWORD=<password>
```

`python run_fios.py` then copies all the server's records into `backend/data/store` and opens the online
dashboard. It does not run a second FIOS (that would double the Jev charges and split the record).
`python run_fios.py --install` repeats the copy every time you log in. If the server is ever down,
`python run_fios.py --local` runs FIOS on the computer as before.

## Looking after it

- Status: `ssh ... ubuntu@IP` then `systemctl status fios`; logs in `~/FIOS/logs/`.
- Update to newer FIOS code: `bash ~/FIOS/deploy/update.sh` (asks for the GitHub token).
- Oracle may suspend an account that nobody logs in to for 30 days: open the Oracle console once a month.
- The server restarts FIOS by itself after a crash or a reboot.
