#!/usr/bin/env bash
# Install ROS 2 Humble on the Orange Pi 5 Pro (Ubuntu 22.04 arm64).
#
# The official packages.ros.org repository fails certificate validation from
# this board's network, so this uses the Tsinghua mirror for the apt source.
# Run as root:  sudo bash tools/install_ros2_humble.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run as root: sudo bash $0" >&2
  exit 1
fi

. /etc/os-release
if [ "${VERSION_CODENAME:-}" != "jammy" ] || [ "$(dpkg --print-architecture)" != "arm64" ]; then
  echo "This script is for Ubuntu 22.04 (jammy) arm64; got ${VERSION_CODENAME:-?} / $(dpkg --print-architecture)" >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
LOG=/tmp/ros2_install.log
exec > >(tee -a "$LOG") 2>&1

echo "[$(date -Is)] ROS2 install start"
apt-get -o DPkg::Lock::Timeout=600 update
apt-get -o DPkg::Lock::Timeout=600 install -y --no-install-recommends \
  locales software-properties-common curl gnupg ca-certificates lsb-release \
  build-essential cmake pkg-config

locale-gen en_US en_US.UTF-8
update-locale LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8
add-apt-repository -y universe

install -d /usr/share/keyrings
curl -fsSL https://raw.githubusercontent.com/ros/rosdistro/master/ros.key \
  -o /usr/share/keyrings/ros-archive-keyring.gpg

CODENAME=$(. /etc/os-release && echo "$UBUNTU_CODENAME")
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/ros-archive-keyring.gpg] https://mirrors.tuna.tsinghua.edu.cn/ros2/ubuntu $CODENAME main" \
  > /etc/apt/sources.list.d/ros2.list
echo "--- ROS2 apt source ---"
cat /etc/apt/sources.list.d/ros2.list

apt-get -o DPkg::Lock::Timeout=600 update
apt-get -o DPkg::Lock::Timeout=600 install -y \
  ros-humble-desktop \
  python3-colcon-common-extensions \
  python3-rosdep \
  python3-vcstool

if [ ! -f /etc/ros/rosdep/sources.list.d/20-default.list ]; then
  rosdep init || echo "[WARN] rosdep init failed"
fi

echo "[$(date -Is)] ROS2 install done"
echo "Then as the normal user: source /opt/ros/humble/setup.bash && rosdep update"
