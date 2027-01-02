import sys

if __name__ == "__main__":
    if sys.argv[1:] == ["--script"]:        # processus séparé qui exécute un script de filtre
        from medianc.scriptrun import main
    else:
        from medianc.ui import main
    main()
