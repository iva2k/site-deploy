FROM ubuntu:26.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    apache2 ca-certificates curl git jq openssh-server openssl python3 python3-yaml rsync \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
    && mkdir -p /run/sshd && a2enmod headers deflate remoteip \
    && echo 'Listen 127.0.0.1:880' > /etc/apache2/ports.conf \
    && echo 'ServerName example.test' >> /etc/apache2/apache2.conf
WORKDIR /repo
COPY . .
RUN chmod 755 bin/site-hosting scripts/*.sh tests/bin/* tests/fail/* && install -m 755 tests/systemctl /usr/local/bin/systemctl
