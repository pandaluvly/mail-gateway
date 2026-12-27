# Security

Report a vulnerability through GitHub private vulnerability reporting on this repository. Please do not open a public issue.

A Google app password opens the whole mailbox, including sending. This service uses it to send only drafts that a key with the `gui` right asks for, but anyone who can read the service's environment can send anything. Revoke it at <https://myaccount.google.com/apppasswords>.
