# If your computer does not start properly

Stay calm: none of this deletes your files. Start with step 1 and stop as soon as it works.

**Put this page on your phone before you change your boot look.** Also start your second kernel once (it is directly below the
normal one in the boot menu) and see whether screen and keyboard work. A USB stick with the installer of CachyOS or Arch Linux is
good to have. You only need it for steps 5 and 6.

## 1. Start the other kernel

Switch the computer off (hold the power button), start it, and pick the **other kernel** in the boot menu, for example the one
that ends in `-lts`. It has the old splash, unless updates were installed since you changed the look. If a countdown runs, press
an arrow key to stop it.

Take the entries at the **very top**. The ones below `Snapshots` have the same names, but they start an old copy of your system.

When it runs, do step 4. If it does not, or if there is no other kernel, go by what you see:

- a picture that hangs, or a black screen: step 2
- a message with `PANIC`: step 3
- no menu, or a menu without entries: step 5
- anything else: step 6

## 2. The picture hangs, or the screen stays black

- Wait one minute. A splash that gets stuck while it is loaded is ended by itself. Then the start goes on, or the question for your
  disk password appears as plain text. What you typed before that is lost, so type it again. After
  the password it can stand still for another 20 seconds.
- **You cannot read the question for your disk password?** Press `Esc`. You get plain text instead of the picture. Type your
  password and press Enter.
- **The picture reacts neither to `Esc` nor to typing?** With an encrypted disk it can get stuck in a way that nothing ends, for
  example after the question is drawn. Do not wait any longer. Switch off, start again, mark your entry in the boot menu, and press
  `e`. In the line that begins with `cmdline:` delete the word `splash`, then press `F10` (or Ctrl+X). This start then shows only
  text. It counts for this one time and changes nothing for good.

When the computer is running, do step 4. If no kernel starts this way either, go to step 6.

If it hangs while switching off, wait two minutes. If the computer is still on then, hold the power button.

## 3. A message with "PANIC"

**"... hash ... does not match"** or **"Failed to open ..."**: one boot file is not complete, for example because the power went
out while it was written. Press any key to get back to the menu, start the other kernel (step 1), then do step 4. That builds the
file again. You have only one kernel? Then go to step 6.

**"CHECKSUM MISMATCH FOR CONFIG FILE"**: no menu appears at all. Often there is a way without a USB stick:

1. Switch off (hold the power button), start again, and open the list of start devices of your computer (often F12, F11 or Esc
   right after switching on).
2. Take the entry with the name of your disk, or `UEFI OS`, and not the one that is called `Limine`.
3. Does the menu appear now? Start your kernel, open a terminal, type this line, and then do step 4:

       sudo limine-enroll-config

Is there no such entry, or does the message come again? Then go to step 6.

## 4. Take the look back

When the computer is running, open a terminal:

    onigiri boot undo

If Onigiri itself does not work any more, this does the same:

    sudo /usr/lib/onigiri/boot-helper undo

Your password is refused although it is right? After three failed tries most systems refuse it for ten minutes, also with `sudo`.
Wait that long, then try again.

Wait for the answer. It says when it is done and whether it is safe to restart. If it says that this is a snapshot, restart and
pick one of the entries at the very top.

If the helper is gone too, this builds the boot files again and changes the splash to a simple one:

    sudo plymouth-set-default-theme spinner
    sudo limine-mkinitcpio

## 5. No boot menu at all, or an empty one

You see `config file not found`, or no entries. Now you need the USB stick. Start from it (often F12, F11 or Esc right after
switching on). If the stick is in the list twice, take the entry with `UEFI` in its name. Choose to try the system without
installing it, and open a terminal. The stick of Arch Linux has no desktop, there you can type right away.

1. Find the boot partition. It is the small one (up to a few GB) with `vfat` behind it. The stick itself is listed as well, do not
   take that one.

       lsblk -o NAME,SIZE,FSTYPE,MODEL

2. Repair it and look inside. Put the name you found in place of `NAME`, for example `nvme0n1p1` or `sda1`:

       sudo fsck.fat -a /dev/NAME
       sudo mount /dev/NAME /mnt
       du -b /mnt/limine.conf*

   The first line may print a few remarks. That is fine. If the last one finds nothing, it is the wrong partition:
   `sudo umount /mnt`, then try another one. No partition has such a file? Then go to step 6.

3. Bring back a copy of the menu file. There may be up to three. Take the first one of this list that is there. The number in
   front of the name is the size. If it is 0, the copy is empty: take the next one.

   - `limine.conf.onigiri-copy` is from right before the last change.
   - `limine.conf.onigiri-before` is the menu from before Onigiri.
   - `limine.conf.old` was kept by Limine's own tools.

   Put its name in place of `COPY`:

       sudo cp /mnt/COPY /mnt/limine.conf
       sudo sed -i '1i HASH_MISMATCH_PANIC: no' /mnt/limine.conf
       sudo umount /mnt

   The second line lets you start although a checksum may be out of date. Is there no copy? Go to step 6, it makes a new menu.

4. Restart without the stick and pick the other kernel, if there is one. If a warning about a hash appears, press `Y`. The boot
   menu only knows the English keyboard. On a German one, press `Z` instead.

   - The menu is empty again? Do this step once more, with the next copy.
   - No kernel starts, or it says "CHECKSUM MISMATCH FOR CONFIG FILE"? Go on with step 6.

5. When it runs, open a terminal, build everything again and take the extra line out. Your boot partition is usually `/boot`:

       sudo limine-mkinitcpio
       sudo sed -i '/^HASH_MISMATCH_PANIC/d' /boot/limine.conf
       sudo limine-enroll-config
       sync

   Then do step 4 of this page.

## 6. No kernel starts

The boot files have to be built again from the USB stick. Your own files are not touched. Start from the stick and open a
terminal, as in step 5.

1. See how the stick was started:

       ls /sys/firmware/efi

   If it says `No such file or directory`, restart and take the entry of the stick with `UEFI` in its name. Is there none? Then go
   on with 2.

2. Find two partitions: the small `vfat` one, as in step 5 (`BOOT` below), and the large one with your system (`ROOT` below).

       lsblk -o NAME,SIZE,FSTYPE,MODEL

   Only if the large one says `crypto_LUKS`: unlock it with your disk password. You see nothing while you type, and the keyboard
   may be set to English. From then on, write `/dev/mapper/root` instead of `/dev/ROOT`.

       sudo cryptsetup open /dev/ROOT root

3. Put both together. Type only **one** of these two lines. The first is for `btrfs`, as CachyOS sets it up, the second for
   `ext4`. If the one you took ends with an error, take the other.

       sudo mount -o subvol=/@ /dev/ROOT /mnt
       sudo mount /dev/ROOT /mnt

   Now the boot partition. It may be damaged, and then nothing can be written to it, so it is repaired first:

       sudo fsck.fat -a /dev/BOOT
       sudo mount /dev/BOOT /mnt/boot
       ls /mnt/boot /mnt/etc/fstab

   You have to see `EFI` and `/mnt/etc/fstab`. If one of them is missing, a name was wrong: `sudo umount -R /mnt`, then go back to
   2.

4. Build the boot files, with the tools of your own system. This takes a few minutes. The first line may say that there is no such
   file. That is fine.

       sudo sed -i '/^HASH_MISMATCH_PANIC/d' /mnt/boot/limine.conf
       sudo arch-chroot /mnt limine-mkinitcpio
       sudo arch-chroot /mnt limine-enroll-config

   For each kernel, you have to see `Updated: /boot/limine.conf`. The last line only matters if a checksum of the menu is built
   into Limine. It does no harm otherwise.

   Only if it says `Kernel command line is not available`: take it from the old menu with this line, then type the three lines
   above again.

       grep -m1 cmdline: /mnt/boot/limine.conf | sed 's/.*cmdline: *//' | sudo tee /mnt/etc/kernel/cmdline

   If it says `kernel installations failed` for another reason, do not restart yet. Take a photo and ask, see below.

5. Finish, restart without the stick, then do step 4 of this page:

       sudo umount -R /mnt

   Does the menu only show the name of your system? Press Enter, and the kernels appear below it.

It still does not start? Take a photo of the message and ask in the forum of your distribution. Your files are still there.

## Good to know

- **Do not install updates while a snapshot is running.** That replaces the boot files of your normal system with ones that do not
  fit it.
- A start from a snapshot is fine to look around and to copy files.
- After you see "DO NOT RESTART YET", leave the computer on and do step 4. The message also says where copies of the old files
  are.
- Not sure? `onigiri boot status --full` only looks, and says at the end whether it is safe to restart.
- A file `FSCK0000.REC` on the boot partition is a leftover of the repair with `fsck.fat`. You can delete it when everything
  works.
