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

To override `TDM8_SERIAL`, `AVB_JOURNAL` or `TDM8_USB0_IP`, set it with `env_set` from [Settings files](medium/settings.md#change-one-value), and reboot only after `SET OK`.

Reboot as that page says: over SSH, or on the SK's J15 console, never with driven leads on a PB2.

Values may hold letters, digits and `_ . / : + -` only.

The two USB MACs are not changed at this level. A wrong one can stop the USB link and, with it, Ethernet; `env_set` refuses them.

A value with any other character makes provisioning stop at boot, in both slots. `env_set` runs that check first and refuses such a value.

If it gets through, the console shows `Invalid identity value`, and Ethernet and the AVB stack stay off. The USB link may still come up later in the boot, but nothing promises it.

So plan the way back first: an SK's serial console, or the [card repair](medium/settings.md#fix-a-file-from-another-pc). A PB2 has only the card ([No network left](medium/settings.md#no-network-left)).

The Milan entity's serial field holds 64 bytes. A longer `TDM8_SERIAL` stays whole on USB; the controller keeps its first 64 bytes and logs a warning.

### What each change touches

| Change | Also changes | Check after the reboot, on the **board** |
|---|---|---|
| `TDM8_SERIAL` | the USB serial; a PC may show the board as a new device | `cat /sys/kernel/config/usb_gadget/g/strings/0x409/serialnumber` |
| `AVB_JOURNAL` | the controller's saved names, maps and bindings | `milan-bridge.sh journal-path` |

Neither changes the network addresses, so your SSH login keeps working. Check it in a new terminal after the reboot.

For a provisioned name, `journal-soc-` and the device ID, the controller adds the model ID, as `journal-path` prints.

A name of the form `journal-`, hex digits, `.bin` takes the model's own journal instead. Other names are used as they are ([source](../milan-linux/scripts/milan-bridge.sh)).

A new path starts from defaults; a path to an existing journal loads that journal's settings.

Undo: in a new login, paste the [Settings commands](medium/settings.md#change-one-value) again, then `env_undo && reboot`.

Use SSH or the SK's J15 console. On a PB2, disconnect TX and any pulled-up RX before applying or undoing the change.

Keep ground connected until power is off ([why](entry/first-boot.md#the-serial-adapter-optional)). Run the same checks after the reboot.

If `/data` cannot be written, the board still runs with the derived identity, and its SSH host keys last until the next boot only.

## SSH keys

The board's SSH host keys are made on first boot in `/data/etc/ssh` and linked into `/etc/ssh`. So a PC that knows the board sees the same key after an update.

The keys that may log in as root are read from `/data/etc/ssh/authorized_keys`. The image ships none. On the **PC**, in a Linux or macOS terminal, to add your public key:

```sh
ssh bosphorus 'umask 077; cat >> /data/etc/ssh/authorized_keys' < ~/.ssh/id_ed25519.pub
ssh bosphorus 'chmod 0700 /data/etc/ssh; chmod 0600 /data/etc/ssh/authorized_keys'
```

In PowerShell, the first line is:

```powershell
Get-Content "$env:USERPROFILE\.ssh\id_ed25519.pub" | ssh bosphorus 'umask 077; cat >> /data/etc/ssh/authorized_keys'
```

Use the name of your own public key file. The modes matter: the SSH server ignores the file if others can write to it or its folder.

Retest a key-only login in a new terminal. It must print `ok` without asking for a password:

```sh
ssh -o BatchMode=yes bosphorus echo ok
```

Password login stays on. Change the root password in each slot, as [First boot](entry/first-boot.md#4-change-the-password) says.

Undo: remove your line from `authorized_keys`. Then check that the password alone still logs in: `ssh -o PubkeyAuthentication=no bosphorus echo ok`.

## Network and hostname

The board takes an Ethernet address by DHCP by default. To change that, put a complete `interfaces` file in `/data/etc/network/interfaces.d/local`.

Each boot copies that file over the running slot's `/etc/network/interfaces`, also the first boot of a newly installed slot.

The copy stays in the slot: removing your file later does not bring the slot's own file back.

The steps below start from [the image's own file](../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/network/interfaces), without its comments.

Keep the two `lo` lines: the board needs its loopback interface. Change only the `eth0` part.

A hostname, such as `bosphorus-studio`, goes in `/data/etc/hostname`. Letters, digits, dots and dashes only; any other name is refused at boot. The default is `bosphorus`.

The hostname is also copied into the slot, and set before the system log starts, so every log line of that boot carries it.

Both files stay on `/data`. Every slot, and every release you install later, takes them at its next boot instead of its own default.

### Change them

On the **board**, paste the [Settings commands](medium/settings.md#change-one-value) first.

Then write the new text to a scratch file. This one holds the image's own file: edit its `eth0` part before you paste it.

```sh
cat > /tmp/interfaces.new <<'EOF'
auto lo
iface lo inet loopback

auto eth0
iface eth0 inet dhcp
EOF
```

Save the state now in use, once, then put the new file in place:

```sh
file_save /data/etc/network/interfaces.d/local /etc/network/interfaces &&
  grep -qx 'iface lo inet loopback' /tmp/interfaces.new &&
  file_copy /tmp/interfaces.new /data/etc/network/interfaces.d/local && echo "SET OK: network; reboot to apply"
```

For the hostname, the same way:

```sh
printf '%s\n' bosphorus-studio > /tmp/hostname.new
file_save /data/etc/hostname /etc/hostname &&
  grep -qx '[a-zA-Z0-9.-][a-zA-Z0-9.-]*' /tmp/hostname.new &&
  file_copy /tmp/hostname.new /data/etc/hostname && echo "SET OK: hostname; reboot to apply"
```

`file_save` makes the folder when it is missing. With no file of yours yet, it saves the slot's file in use, so the undo brings that back.

Reboot only after `SET OK`.

Use SSH or the SK's J15 console. On a PB2, disconnect TX and any pulled-up RX before applying or undoing the change.

Keep ground connected until power is off ([why](entry/first-boot.md#the-serial-adapter-optional)). To go back to the image's defaults, run both steps with the text above unchanged and `bosphorus` as the name.

### What can break

A wrong `interfaces` file can take the board off Ethernet. Keep the USB link, an SK's serial console, or the [card repair](medium/settings.md#fix-a-file-from-another-pc) as a second way in before the reboot.

Retest after the reboot, on the **board**: `hostname` and `ip -br addr show eth0`. Then log in over Ethernet with the new address in a new terminal, and run the [First sound](entry/first-sound.md) checks.

Once both pass and you keep the change, close the saved state: `file_keep /data/etc/network/interfaces.d/local`, and the same for `/data/etc/hostname`.

### Undo

Removing your files is not enough: each slot keeps the last copy. Instead, put back the saved state; every slot copies it at its next boot.

On the **board**, in a new login, paste the [Settings commands](medium/settings.md#change-one-value) again. Then run only the line you need:

```sh
file_undo /data/etc/network/interfaces.d/local && echo "UNDO OK: network"
file_undo /data/etc/hostname && echo "UNDO OK: hostname"
```

Check the file before you reboot, such as `cat /data/etc/hostname`. Reboot as for the change.

After the reboot, check `hostname` and the Ethernet address as above, and log in again in a new terminal.

If no login works, use the [card repair](medium/settings.md#fix-a-file-from-another-pc) on a Linux PC. After `data_mount`, run `data_undo etc/network/interfaces.d/local` or `data_undo etc/hostname`.

Then check the file, such as `data_ready && sudo cat "$DATA_DIR/etc/hostname"`, and `data_umount`. Boot the board and log in anew.

## The model ID

The model ID is set once, in [entity.conf](../milan-linux/config/entity.conf). The entity's descriptors, its journal and the default USB serial come from it.

The prototype prefix is locally administered. A production model ID and Milan certification are separate steps.
