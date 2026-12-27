using System;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;

namespace WxDotBridge;

public partial class Scenery : UserControl
{
    bool moving;
    public Scenery() => InitializeComponent();
    public void SetListening(bool listening)
    {
        bool animate = listening && IsVisible && SystemParameters.ClientAreaAnimation;
        if (moving == animate) return;
        moving = animate;
        Motion.BeginAnimation(TranslateTransform.XProperty, !animate ? null :
            new DoubleAnimation(-340, 390, TimeSpan.FromSeconds(31)) {
                BeginTime = TimeSpan.FromSeconds(-15), RepeatBehavior = RepeatBehavior.Forever
            });
    }
}
