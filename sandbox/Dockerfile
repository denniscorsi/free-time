# The resident's machine. It runs with no network, a read-only system,
# and one writable folder: /home/resident.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8

# A general toolbox. Nothing here points toward any particular activity.
RUN apt-get update -q && apt-get install -y -q --no-install-recommends \
      bash coreutils findutils grep sed gawk diffutils file less tree nano vim-tiny \
      tzdata ca-certificates \
      python3 python3-numpy python3-pil python3-matplotlib python3-markdown python3-jinja2 python3-yaml \
      nodejs git sqlite3 jq bc zip unzip \
      gcc libc6-dev make \
      imagemagick \
    && rm -rf /var/lib/apt/lists/*

# ubuntu:24.04 ships a default user with uid 1000; replace it.
RUN (userdel -r ubuntu 2>/dev/null || true) && useradd -m -u 1000 -s /bin/bash resident

USER resident
WORKDIR /home/resident
CMD ["sleep", "infinity"]
