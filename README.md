# Lunoriy SSD

Health, speed and care for Samsung NVMe drives on Linux, in the look of Lunoriyfin and Lunoriy Chat. GTK 4 and Python, with a small measuring program in C.

![Overview](images/overview.jpg)

| Speed | Care | Details |
| --- | --- | --- |
| ![Speed](images/speed.jpg) | ![Care](images/care.jpg) | ![Details](images/details.jpg) |

Real drives, really measured.

- **Overview** health, live temperature, written data against the warranty, storage, and hints (slow PCIe connection, full partition, interrupted TRIM).
- **Speed** sequential and random access, compared with Samsung's figures and earlier runs. Uses a nameless temporary file, so nothing stays behind.
- **Care** TRIM now and every week, self-test of the drive, free space as reserve.
- **Details** all health values, firmware, PCIe connection.

It needs no root service: health comes from UDisks, TRIM from systemd's `fstrim.service`. Only starting TRIM or a self-test asks for your password. Left out on purpose: secure erase, firmware flashing, partitioning.

## Install
```sh
sudo pacman -S python-gobject python-cairo libadwaita udisks2 gcc   # Arch Linux
git clone https://github.com/Lunoriy/lunoriy-ssd.git && cd lunoriy-ssd
./install.sh            # ./install.sh --remove takes it away again
```

## For developers
- `drives.py` data and hints (rated values in `RATED`), `bench.c` + `speed.py` measuring, `app.py` window and pages, `parts.py` building blocks, `motion.py` animations (from Lunoriyfin).
- Tests: `python3 tests/test_drives.py` and `tests/headless.sh 1400x1000 python3 tests/shots.py <folder>`

The blur behind the window comes from a desktop that provides it, such as [liquid-glass](https://github.com/Lunoriy/liquid-glass).

MIT, see [LICENSE](LICENSE). Not affiliated with Samsung.
