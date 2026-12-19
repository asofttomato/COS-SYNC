"""Portable COS-SYNC release signing with an encrypted RSA PKCS#8 private key."""
import argparse
import base64
import getpass
import os
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ROOT = Path(__file__).resolve().parents[1]
KEY = ROOT/'publisher/release-signing.pem'
PUBLIC = ROOT/'setup/public.xml'


def public_xml(key):
    numbers = key.public_key().public_numbers()
    def encode(value):
        return base64.b64encode(value.to_bytes((value.bit_length()+7)//8,'big')).decode('ascii')
    return ('<RSAKeyValue><Modulus>'+encode(numbers.n)+'</Modulus><Exponent>'+
            encode(numbers.e)+'</Exponent></RSAKeyValue>')


def open_key(path=KEY, create=False):
    if create:
        if path.exists():
            raise SystemExit('发布私钥已经存在，拒绝覆盖。')
        password = getpass.getpass('新发布私钥密码（请妥善记住）: ').encode()
        if not password or password != getpass.getpass('再次输入密码: ').encode():
            raise SystemExit('密码不能为空，两次输入必须一致。')
        key = rsa.generate_private_key(public_exponent=65537,key_size=3072)
        data = key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                                 serialization.BestAvailableEncryption(password))
        path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        descriptor = os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(descriptor,'wb') as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        PUBLIC.write_text(public_xml(key)+'\n',encoding='utf-8')
        print('加密发布私钥已保存在',path)
    else:
        password = getpass.getpass('发布私钥密码: ').encode()
        key = serialization.load_pem_private_key(path.read_bytes(),password=password)
    if not isinstance(key,rsa.RSAPrivateKey) or key.key_size != 3072:
        raise SystemExit('发布密钥必须为 RSA-3072。')
    if PUBLIC.read_text().strip()!=public_xml(key):
        raise SystemExit('私钥与仓库发布公钥不匹配。')
    return key


def sign_archive(key, source, output):
    payload = source.read_bytes()
    signature = key.sign(payload,padding.PKCS1v15(),hashes.SHA256())
    output.write_bytes(payload+signature)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=('create','sign'))
    parser.add_argument('--key',type=Path,default=KEY)
    parser.add_argument('--input',type=Path)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if args.action=='create':
        open_key(args.key,True)
    else:
        if args.input is None or args.output is None:
            parser.error('sign requires --input and --output')
        sign_archive(open_key(args.key),args.input,args.output)
