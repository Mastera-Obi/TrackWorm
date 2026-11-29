"""Draw the scalable, two-tone Windows app icon."""

from pathlib import Path

from PIL import Image, ImageDraw


def main():
    # Coordinates are in a 256-unit design space. Render oversize for the 16px taskbar icon.
    scale = 4
    image = Image.new("RGBA",(256*scale,256*scale))
    pen = ImageDraw.Draw(image)
    def box(coords):
        return tuple(int(n*scale) for n in coords)
    pen.rounded_rectangle(box((9,9,247,247)),radius=55*scale,fill="#ffffff",
                          outline="#333333",width=7*scale)
    def ribbon(points,width,ink):
        pts = [box(p) for p in points]
        pen.line(pts,fill=ink,width=width*scale,joint="curve")
        radius = width*scale/2
        for x,y in pts:
            pen.ellipse((x-radius,y-radius,x+radius,y+radius),fill=ink)
    course=[(49,167),(72,167),(88,164),(99,157),(114,133),(124,116),(136,107),
            (149,104),(174,104),(187,98),(194,89),(198,77)]
    ribbon(course,29,"#252525")
    ribbon(course,5,"#ffffff")
    for x,y in (course[0],course[-1]):
        pen.ellipse(box((x-11,y-11,x+11,y+11)),fill="#ffffff",outline="#252525",width=5*scale)
    x,y = course[-1]
    pen.ellipse(box((x-6,y-6,x+6,y+6)),fill=(24,188,169,255))
    image = image.resize((256,256),Image.Resampling.LANCZOS)
    target = Path(__file__).resolve().parents[1]/"windows/TrackWorkbench.ico"
    image.save(target,sizes=[(n,n) for n in (16,20,24,32,40,48,64,128,256)])


if __name__=="__main__":
    main()
