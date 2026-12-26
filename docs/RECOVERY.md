# If your computer does not start properly

Stay calm: none of this deletes your files. Start with step 1 and stop as soon as it works.

**Put this page on your phone before you change your boot look.** Also start your second kernel once (it is directly below the
normal one in the boot menu) and see whether screen and keyboard work. A USB stick with your Linux installer is good to have. You
only need it for step 5.

## 1. Start the other kernel

Switch the computer off (hold the power button), start it, and pick the **other kernel** in the boot menu, for example the one
that ends in `-lts`. It still has the old splash. If a countdown runs, press an arrow key to stop it.

Take the entries at the **very top**. The ones below `Snapshots` have the same names, but they start an old copy of your system.

Then do step 4.

## 2. The picture hangs, or the screen stays black

- Wait one minute. A stuck splash is ended by itself, and the start goes on.
- **You cannot read the question for your disk password?** Press `Esc`. You get plain text instead of the picture. Type your
  password and press Enter.
- Still nothing? Switch off, start again, mark your entry in the boot menu, and press `e`. In the line that begins with
  `cmdline:` delete the word `splash`, then press `F10` (or Ctrl+X). This start then shows only text. It counts for this one
  time and changes nothing for good.

If it hangs while switching off, wait one minute, then hold the power button.

## 3. "PANIC ... hash ... does not match"

One boot file is not complete, for example because the power went out while it was written. Press any key to get back to the menu,
start the other kernel (step 1), then do step 4. That builds the file again.

## 4. Take the look back

When the computer is running, open a terminal:

    onigiri boot undo

If Onigiri itself does not work any more, this does the same:

    sudo /usr/lib/onigiri/boot-helper undo

Wait for the answer. It says when it is done and whether it is safe to restart. If it says that this is a snapshot, restart and
pick one of the entries at the very top.

If the helper is gone too, this builds the boot files again and changes the splash to a simple one:

    sudo plymouth-set-default-theme spinner
    sudo limine-mkinitcpio

## 5. No boot menu at all, or an empty one

You see `config file not found`, or no entries. Now you need the USB stick. Start from it (often F12, F11 or Esc right after
switching on), choose to try the system without installing it, and open a terminal.

1. Find the boot partition. It is the small one (up to a few GB) with `vfat` behind it. The stick itself is listed as well, do not
   take that one.

       lsblk -o NAME,SIZE,FSTYPE,MODEL

2. Repair it and look inside. Put the name you found in place of `NAME`, for example `nvme0n1p1` or `sda1`:

       sudo fsck.fat -a /dev/NAME
       sudo mount /dev/NAME /mnt
       ls /mnt

   If you do not see any name that begins with `limine.conf`, it is the wrong partition: `sudo umount /mnt`, then try another one.

3. Bring back the menu from before Onigiri. If there is no such file, use `limine.conf.old` instead:

       sudo cp /mnt/limine.conf.onigiri-before /mnt/limine.conf
       sudo sed -i '1i HASH_MISMATCH_PANIC: no' /mnt/limine.conf
       sudo umount /mnt

   The second line lets you start although a checksum may be out of date.

4. Restart without the stick and pick the other kernel. If a warning about a hash appears, press `Y`.
5. When it runs, build everything again and take the extra line out. Your boot partition is usually `/boot`:

       sudo limine-mkinitcpio
       sudo sed -i '/^HASH_MISMATCH_PANIC/d' /boot/limine.conf
       sync

   Then do step 4 of this page.

## Good to know

- **Do not install updates while a snapshot is running.** That replaces the boot files of your normal system with ones that do not
  fit it.
- A start from a snapshot is fine to look around and to copy files.
- After you see "DO NOT RESTART YET", leave the computer on and do step 4. The message also says where copies of the old files are.
- Not sure? `onigiri boot status --full` only looks. An empty list behind `"damaged"` means that all boot files check out.
