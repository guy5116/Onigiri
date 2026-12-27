# How Onigiri changes the boot menu and the splash

A mistake in this part can leave you with a computer that does not start. So it is built differently from the rest of Onigiri: it
does little, it does it in one file, and it does not trust anybody, Onigiri included. If something has gone wrong already, go to
[RECOVERY.md](RECOVERY.md).

## The parts

| | runs as | does |
|---|---|---|
| `onigiri/boot/client.py` | you | draws the pictures, picks the colours, asks, shows the answer |
| `/usr/lib/onigiri/boot-helper` | root, after your password | checks everything again, changes the files, puts them back |
| `io.github.guy5116.onigiri.policy` | | tells polkit that the helper needs an administrator's password |

The helper is a copy of `onigiri/boot/helper.py`. It uses nothing but Python's standard library, so you can read it from top to
bottom. `sudo packaging/install-boot-helper` installs it and the policy, and nothing else. `--uninstall` removes both, but only
once no look from Onigiri is in place, because without the helper there is no `undo`.

    onigiri boot check       every check of a real installation, with a trial build, but without changing anything
    onigiri boot install     the real thing
    onigiri boot undo        the look from before Onigiri
    onigiri boot backup      keep the current look
    onigiri boot restore ID  go back to a backup

## What it works with

- **Menu:** Limine, with its `limine.conf` at the top of a FAT boot partition.
- **Splash:** Plymouth, on systems that build their boot images with `limine-mkinitcpio`, as CachyOS does.

Anything else is refused with a sentence that says why: GRUB, systemd-boot, dracut, plain mkinitcpio, unified kernel images. It is
better to change nothing than to change something that cannot be checked.

## What changes, and what never does

**Menu.** In `limine.conf` only look settings above the first entry change: the title, the colours, the margins, the wallpaper and
the font. They stand between two marks, `# >>> onigiri` and `# <<< onigiri`. Look settings that were there before are taken out and
come back with `undo`. Every other line stays where it is, byte for byte, and everything from the first entry on is compared before
and after. A theme cannot say anything about the timeout, the default entry, the kernel options or checksums. Two new files lie next
to it, `onigiri-menu.png` and `onigiri-menu.f16`, and `limine.conf` holds their checksums: if one gets damaged, Limine leaves it out
and shows a plain menu.

**Splash.** A theme folder in `/usr/share/plymouth/themes/onigiri`, the line `Theme=` in `/etc/plymouth/plymouthd.conf`, and nine
small files that limit how long systemd waits for a stuck splash. Then Limine's own tool builds the boot image again.

- Only the **running** kernel gets the new splash. Your other kernel keeps the old one until you have restarted, seen the new one,
  and ask for the rest with `onigiri boot install --all-kernels`. So there is an entry that is known to start. **Restart once before
  you install updates:** the splash is a setting of the whole system, and an update that rebuilds the boot images of all kernels
  gives it to the other one as well.
- A question for your disk password is always drawn on its own dark or light panel, in a colour that stands out from it, whatever
  the theme says. It also says when Caps Lock is on. `Esc` switches to plain text.

## The way of a change

1. **Look.** All reasons to refuse are checked before the first byte is written: a snapshot is running, an update is running, the
   battery is low, the partition is not mounted or not writable, there is a second `limine.conf` that may win, `limine.conf` is
   protected by a checksum inside Limine or measured by the TPM, a boot file is damaged already, there is not enough room.
2. **Try.** A complete boot image is built in `/var/tmp`. If that fails, or if it would lack a driver that is in use, it ends here.
3. **Copy.** Everything that may change is copied, boot images included. The original look is kept in
   `limine.conf.onigiri-before` and in `/var/lib/onigiri/boot`, and it is never overwritten with one of ours. While a boot image is
   built, `limine.conf.onigiri-copy` holds the menu file as it was a moment ago.
4. **Change.** No restart, sleep or switching off meanwhile. Each file is written next to the old one, checked, and swapped in.
5. **Check.** Every file that an entry points to has to be there and match its checksum. The new boot image has to contain what the
   old one and the trial had.
6. **Back, if anything is wrong.** An error, a full disk, Ctrl+C, a closed terminal: the old files return, byte for byte, and you
   are told whether it is safe to restart. (If Onigiri's own window is ended meanwhile, the change is finished instead.) If something
   could not be put back, the answer says so and keeps the copies.

Your desktop asks for the password, or if it has no program for that, the terminal does. There, answer the question or press Ctrl+C.
Do not put it aside with Ctrl+Z: Onigiri stands still until you come back with `fg`, and the password can then be read while you
type it. That is so with every program that uses `pkexec`.

## What could still go wrong

- **The power goes out while Limine's tool writes the boot image.** This takes one or two seconds, and it is the same risk as with
  every kernel update. The entry of the running kernel may then not start. The other kernel is not touched, and `onigiri boot undo`
  repairs the first one. If the drive also mixes up the order of what it was writing, the menu file itself can be hit. The copy from
  before is already safe on the partition by then: step 5 of RECOVERY.md.
- **You have only one kernel.** Then there is no second entry to fall back to. Onigiri points it out. Installing `linux-lts` is worth
  it, with or without Onigiri.
- **A graphics driver and the splash do not get along.** If the splash gets stuck while it is loaded, a time limit ends it after 20
  to 35 seconds, and once more later in the same start, so it can take a minute until you can log in. Three cases have no such limit,
  all with an encrypted disk: a splash that gets stuck after the password question is drawn, a graphics driver that is not in the boot
  image or is loaded late, and boot images without systemd (`HOOKS` with `udev` and `encrypt` instead of `systemd` and `sd-encrypt`).
  There the word `splash` has to be deleted in the menu for one start: step 2 of RECOVERY.md.
- **You turn on Secure Boot, config enrolling or unified images later.** Run `onigiri boot undo` first. If you forget it, `undo` still
  takes back the splash, but leaves a protected menu alone.

## Who is kept out

The helper runs as root, so the question is what a program that runs as *you* could do with it.

- **It cannot start it quietly.** Every command needs an administrator's password. Only `status`, which reads no input and changes
  nothing, is remembered for a few minutes while the window is open.
- **It cannot hand over anything clever.** A request is JSON with colours, numbers and pictures: no paths, no scripts, no commands.
  Unknown names are refused. Every value has a narrow pattern, so a line break or a `/` cannot sneak a new entry into `limine.conf`.
- **Pictures are taken apart.** They are decoded by the boot loader and by a program that runs as root before your disk is even
  unlocked. So the helper checks each PNG completely, with limits, and writes it anew from its pixels.
- **The splash is a program, so it is not taken from a theme.** Its script comes from a template inside the helper. Themes from the
  internet choose the numbers in it, nothing more.
- **It cannot prepare the ground.** The helper starts with an empty environment, a fixed search path and its own limits, resets
  ignored signals, makes sure that it is not told a wrong kind of computer, does not follow links, and does not start at all if
  somebody other than root could change it.
- **What remains:** somebody who has your password, or who can change what you see on the screen, can of course install an ugly or
  misleading *look*. They could do worse with that password. The boot entries stay out of reach here in any case.

## Where things are

| | |
|---|---|
| `limine.conf.onigiri-before` | the menu file from before Onigiri, next to the real one |
| `limine.conf.onigiri-copy` | the menu file from right before the boot image was built. Left behind only after a power cut |
| `/var/lib/onigiri/boot/original` | the old look of the menu and the old `plymouthd.conf` |
| `/var/lib/onigiri/boot/backups` | your backups and the last ten automatic ones. Only the look, never entries or kernels |
| `/var/tmp/onigiri-boot-*` | copies during a change. Left behind only if something could not be put back |

The tests in `tests/test_boot_helper.py` build a pretended computer and let every single write, every program and every signal fail,
one after the other. After each of them the boot partition has to be byte for byte what it was, or completely and correctly new.
