# setup (parent session): every job below forks from this state
mkdir /tmp/lab
echo the quick brown fox > /tmp/lab/a.txt
echo jumps over the lazy dog >> /tmp/lab/a.txt
echo transformers run kernels >> /tmp/lab/a.txt
# 8 independent jobs, dispatched across vCPUs
cat /tmp/lab/a.txt | wc &
grep the /tmp/lab/a.txt &
cat /tmp/lab/a.txt | tr abc XYZ &
head -n 1 /tmp/lab/a.txt &
grep o /tmp/lab/a.txt | wc &
ls /tmp/lab &
stat /tmp/lab/a.txt &
cat /tmp/lab/a.txt | grep kernels &
wait
echo all jobs joined
