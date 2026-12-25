# Builds only capture-ivc.ko, against the headers of the installed kernel and NVIDIA modules.
OOT := /usr/src/nvidia/nvidia-oot
obj-m := capture-ivc.o
LINUXINCLUDE := -I/usr/src/nvidia/conftest -I$(OOT)/include $(LINUXINCLUDE)
KBUILD_EXTRA_SYMBOLS := $(OOT)/Module.symvers
