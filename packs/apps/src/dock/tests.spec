# input | expected, each line on a fresh window with the sample apps of apps.FACT_SAMPLES (calc is installed, sysmon is not). A tick that finds the apps changed walks four places of each list.

 | ~ Dock: tmk-os-terminal
# the first tick finds the apps and calc, which was never offered: it gets a tile, once
tick | ~ Dock: tmk-os-terminal tmk-calc
tick tick | ~ Dock: tmk-os-terminal tmk-calc
tick tick tick tick | ~ Dock: tmk-os-terminal tmk-calc
# the list is the state: a tile that the file holds shows, an app that is not installed is not offered one
 | ~ Dock: tmk-os-terminal
tick tick | ~ tmk-os-terminal tmk-calc
