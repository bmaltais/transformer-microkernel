# conway

One tool, `conway`: Conway's Game of Life on a board of up to 2,400 cells, every generation computed by the weights. The app that shows it is
`examples/apps/conway` (see examples/apps/README.md for the three lines that install both).

    conway TAG W H N STATE        go on from a state this tool printed
    conway TAG W H N soup SEED    a random board
    conway TAG W H N gun          a glider gun (the board must be 42 x 24 or more)
    conway TAG W H N acorn        the acorn
    conway TAG W H N say TEXT     the text, in a 5 x 7 font

It prints TAG, then a line for each generation (the live cells and the board as letters a-p), then the state to give back.
