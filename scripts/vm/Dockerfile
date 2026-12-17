FROM archlinux:base@sha256:b21322c663be387c0ed9cbc7bbbfe18e41633ad4e7b7c77cfad45f128be20040
RUN pacman -Syu --noconfirm --needed qemu-system-x86 qemu-img \
    qemu-ui-opengl qemu-ui-egl-headless qemu-hw-display-virtio-gpu \
    qemu-hw-display-virtio-gpu-gl qemu-hw-display-virtio-vga qemu-hw-display-virtio-vga-gl \
    edk2-ovmf libisoburn && pacman -Scc --noconfirm
ENTRYPOINT []
