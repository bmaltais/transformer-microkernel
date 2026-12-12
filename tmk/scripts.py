"""Demo / test shell sessions."""

DEMO = """uname
mkdir /tmp/lab
echo hello from weights > /tmp/lab/hi
echo second line >> /tmp/lab/hi
cat /tmp/lab/hi
cat /tmp/lab/hi | wc
ls /tmp/lab
"""

FULL = """help
uname
pwd
mkdir /home/pepe /tmp/lab
cd /home/pepe
pwd
echo the quick brown fox > notes.txt
echo jumps over the lazy dog >> notes.txt
echo transformers can run kernels >> notes.txt
cat notes.txt
wc notes.txt
grep the notes.txt
cat notes.txt | grep o | wc
cat notes.txt | tr abc XYZ | head -n 2
head -n 1 < notes.txt
ls
ls /
stat notes.txt /tmp
ps | grep sh
touch empty
ls -x
rm notes.txt
ls
cat missing
rmdir x
cd /
rm /home/pepe
echo bye
"""
