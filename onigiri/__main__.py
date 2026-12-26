try:
    from onigiri.cli import main

    code = main()
except KeyboardInterrupt:  # already while the program was being loaded
    code = 130
raise SystemExit(code)
