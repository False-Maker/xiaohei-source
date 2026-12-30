#!/bin/bash
# 给云上那台做证书。家里的电脑和小黑只认自己这份根证书签出来的，别人冒充不了。
#   ./证书.sh             只做根证书（第一次），并放进固件源码里
#   ./证书.sh 1.2.3.4     给这个地址签一张
# certs/ca.key 是命根子，只留在这台电脑上，不上传、不给人。它丢了就得重做根证书、重刷固件。
set -euo pipefail
cd "$(dirname "$0")"
umask 077
mkdir -p certs
if [ ! -f certs/ca.key ]; then
  openssl genrsa -out certs/ca.key 2048 2>/dev/null
  openssl req -x509 -new -sha256 -key certs/ca.key -days 7300 -subj "/CN=xiaohei root" -out certs/ca.crt -config <(printf '%s\n' \
    '[req]' 'distinguished_name=dn' 'x509_extensions=v3' '[dn]' '[v3]' 'basicConstraints=critical,CA:TRUE,pathlen:0' \
    'keyUsage=critical,keyCertSign,cRLSign' 'subjectKeyIdentifier=hash')
  echo "做好了根证书"
fi
cp certs/ca.crt ../firmware/xiaohei-bot/ca.pem
chmod 644 certs/ca.crt ../firmware/xiaohei-bot/ca.pem
[ $# -eq 0 ] && exit 0

ip=$1
openssl req -new -newkey rsa:2048 -nodes -keyout certs/server.key -subj "/CN=$ip" -out certs/server.csr 2>/dev/null
openssl x509 -req -sha256 -in certs/server.csr -CA certs/ca.crt -CAkey certs/ca.key -set_serial "0x$(openssl rand -hex 16)" -days 3650 \
  -out certs/server.crt -extfile <(printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature,keyEncipherment' \
  'extendedKeyUsage=serverAuth' "subjectAltName=IP:$ip" 'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid') 2>/dev/null
rm certs/server.csr
openssl verify -CAfile certs/ca.crt certs/server.crt >/dev/null && echo "给 $ip 签好了"
