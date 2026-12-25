#!/bin/bash

# script configures basic libraries necessary for stratux-radar
# script to be run as root on stratux (without a zero pi)
# usage /bin/bash configure_radar_on_stratux.sh

#  use option -u to enable UART for GroundSensor (if hardware is connected)
#  example: /bin/bash configure_radar_on_stratux.sh -u

# set -x
set -Eeuo pipefail
trap 'status=$?; echo "Command failed at line ${LINENO}: ${BASH_COMMAND}" >&2; exit "$status"' ERR
UART=false

# check parameters
while getopts ":u" opt; do
      case $opt in
        u) UART=true ;;
        \?) echo "Invalid option: -$OPTARG"; exit 1 ;;
        :) echo "Option -$OPTARG requires a value."; exit 1 ;;
      esac
    done

if [ "$UART" = true ]; then
  echo "Enabling UART Ground Sensor support"
fi


apt update
apt install git python3-pip -y
# no sound or bluetooth on stratux
# apt install pipewire pipewire-audio pipewire-alsa libspa-0.2-bluetooth libttspico-utils
apt install pipewire pipewire-audio pipewire-alsa libspa-0.2-bluetooth python3-alsaaudio libttspico-utils -y

# handle initram error during build, can be removed late, if stratux image is ok
python_packages=(python3-websockets python3-xmltodict python3-pydbus python3-luma.oled python3-pip python3-pygame python3-numpy python3-scipy python3-gpiozero)
apt_log=$(mktemp)
trap 'rm -f -- "$apt_log"' EXIT
if apt install "${python_packages[@]}" -y 2>&1 | tee "$apt_log"; then
  rm -f -- "$apt_log"
  trap - EXIT
else
  pipeline_status=("${PIPESTATUS[@]}")
  if [ "${pipeline_status[1]}" -ne 0 ] || ! grep -Fq 'mkinitramfs: failed to determine device for /' "$apt_log"; then
    echo "Package installation failed; no applicable initramfs workaround found." >&2
    exit 1
  fi

  initramfs_config=/etc/initramfs-tools/conf.d/zz-stratux-radar-modules.conf
  if [ -e "$initramfs_config" ]; then
    echo "Refusing to overwrite existing $initramfs_config." >&2
    exit 1
  fi
  echo "Root device detection failed; retrying with MODULES=most." >&2
  printf 'MODULES=most\n' > "$initramfs_config"
  dpkg --configure -a
  apt install "${python_packages[@]}" -y
  rm -f -- "$apt_log"
  trap - EXIT
fi

su pi -c "pip3 install  ADS1x15-ADC --break-system-packages"
su pi -c "pip3 install bayesian-filters --break-system-packages"
su pi -c "pip3 install bleak --break-system-packages"
/bin/bash "$(dirname "$0")"/mk_config_webapp.sh -s

# check to get sound running on stratux
# this is the same effect as loginctl enable-linger pi
mkdir -p /var/lib/systemd/linger
touch /var/lib/systemd/linger/pi

# install and start service to start radar
su pi -c "mkdir -p /home/pi/.config/systemd/user/"
cp "$(dirname "$0")"/systemctl-autostart-radar.service /home/pi/.config/systemd/user/autostart-radar.service
chown pi /home/pi/.config/systemd/user/autostart-radar.service ; chgrp pi /home/pi/.config/systemd/user/autostart-radar.service
# create a symlink, do do the same as: systemctl --user -M pi@ enable autostart-radar
su pi -c "mkdir -p /home/pi/.config/systemd/user/default.target.wants"
su pi -c "ln -f -s /home/pi/.config/systemd/user/autostart-radar.service /home/pi/.config/systemd/user/default.target.wants/autostart-radar.service"

if [ "$UART" = true ]; then
  # modify config.txt to enable UART5 for GroundSensor if running on a pi4, so TX is on PIN #33 on pi4, see wiki
  BOOT_CONFIG=/boot/firmware/config.txt
  [ -f "$BOOT_CONFIG" ] || BOOT_CONFIG=/boot/config.txt
  [ -f "$BOOT_CONFIG" ] || { echo "Could not find config.txt under /boot/firmware or /boot" >&2; exit 1; }
  if ! grep -Fxq '# stratux-radar UART5 overlay' "$BOOT_CONFIG"; then
    # append at the end and close with [all], so this works whether or not config.txt already has an [all] section
    printf '\n# stratux-radar UART5 overlay\n[pi4]\ndtoverlay=uart5\n\n[all]\n' >> "$BOOT_CONFIG"
  fi

  # enable sensor UART output
  # for groundsensor, disable ssh over serial cause it is needed for the sensor
  # disable ssh over serial otherwise
  CMDLINE=/boot/firmware/cmdline.txt
  [ -f "$CMDLINE" ] || CMDLINE=/boot/cmdline.txt
  [ -f "$CMDLINE" ] || { echo "Could not find cmdline.txt under /boot/firmware or /boot" >&2; exit 1; }
  sed -i "$CMDLINE" -e "s/console=ttyAMA0,[0-9]\+ //"
  sed -i "$CMDLINE" -e "s/console=serial0,[0-9]\+ //"
  sed -i "$CMDLINE" -e "s/console=tty[0-9]\+ //"
  # for bookworm disable serial-getty, it is whatsoever started by bookworm even if cmdline is changed
  systemctl mask serial-getty@ttyAMA0.service
fi

# change log level of rtkit, otherwise this fills journal with tons of useless info
sed -i '/\[Service\]/a LogLevelMax=notice' /usr/lib/systemd/system/rtkit-daemon.service
# ---------------

# configure pipewire with a increased buffer
su pi -c "mkdir -p /home/pi/.config/pipewire/pipewire.conf.d/"
cp "$(dirname "$0")"/stratux-pipewire.conf /home/pi/.config/pipewire/pipewire.conf.d/10-buffer.conf
chown -R pi:pi /home/pi/.config/pipewire


# copy simple checklist once, can be changed later
cp "$(dirname "$0")"/../config/checklist.example_small.xml "$(dirname "$0")"/../config/checklist.xml
chown pi "$(dirname "$0")"/../config/checklist.xml ; chgrp pi "$(dirname "$0")"/../config/checklist.xml


# disable bluetooth in any case, it is not working directly on Stratux
sed -i 's/-b/ /g' "$(dirname "$0")"/stratux_radar.sh
# set IP to localhost in any case, if someone changes stratux ip
sed -i 's/192.168.10.1/127.0.0.1/g' "$(dirname "$0")"/stratux_radar.sh
# set stratux flag for web app to disable several options
sed -i 's/radarapp.py -t 10/radarapp.py --stratux -t 10/g' "$(dirname "$0")"/stratux_radar.sh


# enable spi
raspi-config nonint do_spi 0