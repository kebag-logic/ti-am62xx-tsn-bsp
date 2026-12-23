# Owner provisioning

**Level: Medium**

This page sets what makes a board yours: its identity, the SSH keys that may log in, its network setup and its hostname. All of it lives on `/data`.

Public images hold no keys and no settings. Provision each board on its own, and never publish a copy of a provisioned `/data` partition.

## How it works

```mermaid
flowchart LR
    Fuse[SoC ID in eFuse] --> Prov[bridge-provision.sh<br/>every boot]
    Local["/data/etc/avb/local.env"] --> Prov
    Prov --> Id["/run/avb/identity.env"]
    Prov -->|only if missing| Local
    Keys["/data/etc/ssh"] -->|linked| Etc["/etc/ssh"]
    If["/data/etc/network/interfaces.d/local"] -->|copied| Slot["/etc/network/interfaces<br/>in the running slot"]
    Host["/data/etc/hostname"] --> Name[hostname]
```

*What provisioning reads on `/data`, and what it writes. The copy of the network file stays in the slot.*

At every boot, `bridge-provision.sh` reads `local.env`, works out the identity and writes it to `/run/avb/identity.env`. The [settings files](medium/settings.md) read that file before `local.env`.

On the first boot, when `local.env` does not exist yet, it is created with the same identity. An existing `local.env` is never rewritten.

## Identity

The identity comes from a number burned into the processor, its eFuse MAC identifier. A hash of it gives a 12-character device ID: one board, always one identity.

| Value | Default | Used for |
|---|---|---|
| `TDM8_SERIAL` | the model ID, a dash and the device ID | the USB serial number and the Milan entity's serial number |
| `TDM8_ECM_DEV_ADDR` | a local MAC from the hash, ending in `:00` | the board's end of the USB network link |
| `TDM8_ECM_HOST_ADDR` | the same MAC, ending in `:01` | the PC's end of the USB network link |
| `AVB_JOURNAL` | a file on `/data` named `journal-soc-`, the device ID and `.bin` | the controller journal: names, maps, bindings |
| `TDM8_USB0_IP` | empty | an IPv4 address on `usb0` ([USB network](medium/usb-network.md)) |

To override a value, set it in `local.env` and reboot. Values may hold letters, digits and `_ . / : + -` only.

Any other character stops provisioning for that boot: the console shows `Invalid identity value`, and that boot's SSH key and network steps are skipped too.

The Milan entity's serial field holds 64 bytes. A longer `TDM8_SERIAL` stays whole on USB; the controller keeps its first 64 bytes and logs a warning.

Changing `AVB_JOURNAL` starts the controller from an empty journal: names, maps and bindings are back to defaults. Set the old path again to get them back.

If `/data` cannot be written, the board still runs with the derived identity, and its SSH host keys last until the next boot only.

## SSH keys

The board's SSH host keys are made on first boot in `/data/etc/ssh` and linked into `/etc/ssh`. So a PC that knows the board sees the same key after an update.

The keys that may log in as root are read from `/data/etc/ssh/authorized_keys`. The image ships none. On the **PC**, to add your public key:

```sh
ssh bosphorus 'umask 077; cat >> /data/etc/ssh/authorized_keys' < ~/.ssh/id_ed25519.pub
ssh bosphorus 'chmod 0700 /data/etc/ssh; chmod 0600 /data/etc/ssh/authorized_keys'
```

Use the name of your own public key file. The modes matter: the SSH server ignores the file if others can write to it or its folder.

Retest: open a new terminal and run `ssh bosphorus true`. It should not ask for a password.

Password login stays on. Change the root password in each slot, as [First boot](entry/first-boot.md#4-change-the-password) says.

Undo: remove your line from `authorized_keys`, then check that the password still logs in.

## Network and hostname

The board takes an Ethernet address by DHCP by default. To change that, put a complete `interfaces` file in `/data/etc/network/interfaces.d/local`.

Each boot copies that file over the running slot's `/etc/network/interfaces`. The copy stays in the slot: removing your file later does not bring the slot's own file back.

So save the slot's own file first, named after the running build. On the **board**, in each slot, before its first boot with your file:

```sh
mkdir -p /data/etc/network/interfaces.d
. /etc/os-release
cp /etc/network/interfaces "/data/etc/network/interfaces.$BUILD_ID"
```

A hostname, such as `bosphorus-studio`, goes in `/data/etc/hostname`. Letters, digits, dots and dashes only; any other name is refused at boot. The default is `bosphorus`.

The hostname is set before the system log starts, so every log line of that boot carries it.

### What can break

A wrong `interfaces` file can take the board off Ethernet. Keep the USB link or the [serial console](entry/first-boot.md#1-connect-the-board) as a second way in before the reboot.

Retest after the reboot: log in over Ethernet with the new address, then run the [First sound](entry/first-sound.md) checks. AVDECC needs no IP address, but logging in does.

### Undo

On the **board**, remove your file, put the saved copy back, and reboot:

```sh
rm /data/etc/network/interfaces.d/local
. /etc/os-release
cp "/data/etc/network/interfaces.$BUILD_ID" /etc/network/interfaces
reboot
```

Do the `cp` in every slot that booted with your file. If no slot can be reached, [fix the files from another PC](medium/settings.md#fix-a-file-from-another-pc).

## The model ID

The model ID is set once, in [entity.conf](../milan-linux/config/entity.conf). The entity's descriptors, its journal and the default USB serial come from it.

The prototype prefix is locally administered. A production model ID and Milan certification are separate steps.
