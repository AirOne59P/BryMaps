
import sys;sys.path.insert(0,sys.argv[1]+"/engine");import bryton_build as b
if hasattr(b,"WATER_ALIAS"): b.WATER_ALIAS.clear()
if __name__=="__main__":
    print(b.build("monaco.mbtiles",sys.argv[2],"m","CMC",(7.40,43.72,7.45,43.76),log=lambda *a:0,z12_mode=sys.argv[3]))
