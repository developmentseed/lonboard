from lonboard._exception_display import ErrorOutput


def test_a_print_gives_one_output():
    output = ErrorOutput(name="RasterLayer")
    print("Tile 0, 0", file=output.open_stdout())
    assert output.outputs == (
        {
            "output_type": "stream",
            "name": "stdout",
            "text": "[RasterLayer] Tile 0, 0\n",
        },
    )
