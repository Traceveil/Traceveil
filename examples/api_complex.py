from fastapi import APIRouter

router = APIRouter()


# Only ONE global value
MAX_SUM = 50


def process_value(value: int, mode: str) -> int:
    global MAX_SUM

    if mode == "strict":
        if value > MAX_SUM:
            MAX_SUM += 10
            return MAX_SUM

        elif value > 5:
            if value % 2 == 0:
                return value * 2
            else:
                return value + 5

        else:
            return value

    elif mode == "relaxed":
        if value >= MAX_SUM:
            return MAX_SUM

        elif value >= 5:
            return value + 2

        else:
            return value + 1

    else:
        match value:
            case 1 | 2 | 3:
                return value * 10

            case 4 | 5 | 6:
                if value % 2 == 0:
                    return value * 3
                else:
                    return value * 2

            case _:
                if value > MAX_SUM:
                    return MAX_SUM
                else:
                    return value


@router.get("/api/complex")
async def complex_endpoint():

    global MAX_SUM

    numbers = [1, 3, 5, 7, 10, 15]
    modes = ["strict", "relaxed", "special"]

    total = 0
    processed = 0

    # Outer loop
    for number in numbers:
        # Outer conditional
        if number < 3:
            total += number

        elif number == 3:
            if MAX_SUM > 40:
                total += 3
            else:
                total += 1

        else:
            # Nested loop
            for mode in modes:
                # Nested conditional
                if mode == "strict":
                    if number > MAX_SUM:
                        total += MAX_SUM

                    elif number > 10:
                        if number % 2 == 0:
                            total += number * 2
                        else:
                            total += number + 5

                    else:
                        total += number

                elif mode == "relaxed":
                    if number >= MAX_SUM:
                        total += MAX_SUM

                    elif number >= 5:
                        total += number + 2

                    else:
                        total += 1

                else:
                    # Switch / match
                    match number:
                        case 1 | 2 | 3:
                            total += 10

                        case 4 | 5 | 6:
                            if number % 2 == 0:
                                total += 20
                            else:
                                total += 15

                        case 7 | 8 | 9:
                            if MAX_SUM > 40:
                                total += 30
                            else:
                                total += 20

                        case _:
                            if number > MAX_SUM:
                                total += MAX_SUM

                            elif number > 10:
                                total += number

                            else:
                                total += 5

                # Function call
                result = process_value(number, mode)

                total += result
                processed += 1

                # Global-dependent condition
                if total > MAX_SUM:
                    if processed > 5:
                        total = MAX_SUM
                    else:
                        total -= 5

                elif total == MAX_SUM:
                    total += 1

                else:
                    if total < 10:
                        total += 2

    # Final nested conditions
    if total > MAX_SUM:
        if processed > 10:
            status = "large"
        elif processed > 5:
            status = "medium"
        else:
            status = "small"

    elif total == MAX_SUM:
        status = "at-limit"

    else:
        if total > 20:
            status = "normal"
        else:
            status = "low"

    return {
        "total": total,
        "processed": processed,
        "status": status,
        "max_sum": MAX_SUM,
    }
