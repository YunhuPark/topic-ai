"""구형 .hwp 변환용 Node 프로세스에 자원 제한을 건 뒤 그 프로세스로 바뀐다(Linux).

document_worker.py의 RLIMIT_AS(주소 공간 384MB)는 쓸 수 없다 — Node(V8)는 시작할 때 실제로 쓰지 않는
주소 공간을 크게 예약해서 바로 죽는다. 대신 실제로 쓰는 메모리를 세는 RLIMIT_DATA로 제한한다.
"""
import os
import sys


def limits():
    import resource
    for key, value in ((resource.RLIMIT_DATA, 384*1024*1024),
                       (resource.RLIMIT_CPU, 10), (resource.RLIMIT_FSIZE, 2*1024*1024),
                       (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, 64)):
        resource.setrlimit(key, (value, value))


if __name__ == '__main__':
    limits()
    os.execv(sys.argv[1], sys.argv[1:])
