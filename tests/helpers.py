def learner_vertical_html(locator, children):
    items = [f'<div class="xblock xblock-student_view-vertical" data-usage-id="{locator}" data-block-type="vertical">',
             '<div class="vert-mod">']
    items.extend(f'<div class="vert vert-{index}" data-id="{child}"></div>'
                 for index, child in enumerate(children))
    items.extend(["</div>", "</div>"])
    return "\n".join(items)
