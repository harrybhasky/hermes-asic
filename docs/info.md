<!---
This file is used to generate your project datasheet. Please fill in the information below and delete any unused
sections.

You can also include images in this folder and reference them in the markdown. Each image must be less than
512 kb in size, and the combined size of all images must be less than 1 MB.
-->

## How it works

**Placeholder design.** This build only exists to prove the Tiny Tapeout flow (RTL test, hardening, precheck,
gate-level test) for the 8x4 tile. After reset it repeatedly transmits the byte `0x48` ('H') as 8N1 UART at
115200 baud (50 MHz clock / 434) on `uo_out[4]`, with two idle bit-times between frames.

It will be replaced by a reprogrammable protocol engine (UART/SPI/I2C, with USB-LS and 10BASE-T as stretch goals).

## How to test

Clock the design at 50 MHz, release reset, and open the RP2350's UART1 RX (GPIO37, `uo_out[4]`) at 115200 8N1.
You should see a continuous stream of `H` characters.

## External hardware

None.
